"""Run real Hermes Kanban workers against a scripted loopback model.

The board is driven to a terminal state instead of a fixed dispatch script:
the loop spawns one worker at a time, tolerates slow, early or hung
dispatches, and every scripted answer is derived from the board itself
(review rounds are counted from task_events, implementer and reviewer
steps from the worker's own tool results). The SQLite and Git assertions
at the end stay exact: they are the contract, the dispatch order is not.
"""
import json
import re
import signal
import sys
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import yaml

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(os.environ.get("MOCK_HERMES_FIXTURE", ROOT / "iac/.test-home/.hermes"))
ROLES = ("orchestrator", "implementer", "reviewer")
TERMINAL = ("done", "blocked", "failed", "cancelled")
NOT_TERMINAL_SQL = ",".join(f"'{status}'" for status in TERMINAL)
SCENARIO_SECONDS = 900
MAX_TOOL_RESULTS = 8
WORKER_SETTLE_SECONDS = 240
DISPATCH_SECONDS = 300
SPAWNED = re.compile(r"->\s*(orchestrator|implementer|reviewer)\b")
PUBLISHED_SHA = re.compile(r"^[0-9a-f]{40}$")


def run(*args, cwd=None, timeout=120):
    return subprocess.check_output(args, cwd=cwd or home, env=env, text=True, timeout=timeout).strip()


def rows(sql):
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
        return conn.execute(sql).fetchall()


def review_round():
    """Current review round, derived from the board instead of a script position."""
    [(count,)] = rows("SELECT count(*) FROM task_events WHERE kind='review_requested'")
    return count


def last_result(messages):
    for message in reversed(messages):
        if message.get("role") == "tool":
            return str(message.get("content") or "")
    return ""


def ended_with_publication(text):
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    return bool(lines) and bool(PUBLISHED_SHA.match(lines[-1]))


def answer(role, messages):
    calls = traces[role]
    if not calls:
        return "kanban_show", {}
    if role == "orchestrator":
        if "kanban_create" not in calls:
            return "kanban_create", dict(
                assignee="implementer", parents=[parent], workspace_kind="dir",
                workspace_path=str(repo), title="Mock delivery",
                body=f"Create ready.txt in {repo} from main. Push mock/task.\n"
                     "Risk: MEDIUM\nAC-01: file contains exactly one line ready with a newline.")
        return "kanban_complete", {"summary": "Planning complete, check ready.txt"}
    round_ = review_round() + (1 if role == "implementer" else 0)
    failing = scenario == "escalate" or (scenario == "rework" and round_ == 1)
    if role == "implementer":
        # The terminal step publishes a commit and prints its SHA last.
        if "terminal" not in calls or not ended_with_publication(last_result(messages)):
            switch = "git switch -c mock/task && " if round_ == 1 else ""
            extra = f"echo extra-{round_} >> ready.txt && " if failing else ""
            return "terminal", {"command": switch + "echo ready > ready.txt && " + extra +
                    "grep -qx ready ready.txt && git add ready.txt && git commit -m fixture && "
                    "git push -u origin mock/task && git rev-parse HEAD"}
        sha = run("git", "rev-parse", "HEAD", cwd=repo)
        if sha == base or run("git", "rev-parse", "refs/heads/mock/task", cwd=origin) != sha:
            raise RuntimeError("The mock branch was not published")
        facts = dict(branch="mock/task", base="main", commit=sha, risk="MEDIUM", criteria={"AC-01": "PASS"},
                     tests=[dict(command="grep -qx ready ready.txt", exit_code=0, result="Matched line")])
        return "kanban_request_review", dict(reviewer="reviewer", summary="Published fixture", metadata=facts)
    # Reviewer: the QA evidence must come from this worker's own conversation,
    # so an early or duplicate dispatch cannot skip the independent check.
    sha = run("git", "rev-parse", "HEAD", cwd=repo)
    if sha == base or run("git", "rev-parse", "refs/heads/mock/task", cwd=origin) != sha:
        raise RuntimeError("The mock branch was not published")
    facts = dict(branch="mock/task", base="main", commit=sha, risk="MEDIUM", criteria={"AC-01": "PASS"})
    qa = (f'test "$(git rev-parse HEAD)" = {sha} && '
          'test "$(git diff --name-only main...HEAD)" = ready.txt && '
          'echo ready > "$TMPDIR/expected" && '
          '{ cmp "$TMPDIR/expected" ready.txt; rc=$?; '
          'case "$rc" in 0) echo EXACT_MATCH;; 1) echo MISMATCH;; *) exit "$rc";; esac; exit "$rc"; }')
    evidence = last_result(messages)
    if ("MISMATCH" if failing else "EXACT_MATCH") not in evidence:
        return "review_check", {"command": qa}
    facts.update(independent="Compare every byte", regression="Diff limited to ready.txt",
                 tests=[dict(command=qa, exit_code=int(failing), result="extra line" if failing else "identical")],
                 findings=[])
    if not failing:
        return "kanban_complete", dict(summary="Approved exact content", metadata=facts | dict(verdict="APPROVE"))
    facts["criteria"]["AC-01"] = "FAIL"
    facts["findings"].append(dict(severity="MAJOR", location="ready.txt:2", impact="unexpected second line",
                                  fix="remove extra line", verify=qa))
    final = round_ >= 3
    facts["verdict"] = "ESCALATE" if final else "REQUEST_CHANGES"
    return ("kanban_block" if final else "kanban_request_changes"), {"reason": json.dumps(facts)}


class Mock(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/api/show":  # Optional Ollama discovery probe.
                self.send_error(404)
                return
            role = data.get("model", "unknown").split("/")[-1]
            print("POST", self.path, role, flush=True)
            if role not in ROLES or not self.path.endswith("/chat/completions"):
                raise ValueError("Unexpected endpoint or model")
            message = {"role": "assistant", "content": "Done"}
            reason = "stop"
            if data.get("tools") and traces[role][-1:] not in (["kanban_complete"], ["kanban_request_review"], ["kanban_request_changes"], ["kanban_block"]):
                name, args = answer(role, data["messages"])
                if name not in [t["function"]["name"] for t in data["tools"]]:
                    raise RuntimeError(f"Missing tool {name}")
                traces[role].append(name)
                print(role, name, flush=True)
                results = sum(1 for m in data.get("messages") or [] if m.get("role") == "tool")
                if results > MAX_TOOL_RESULTS:
                    raise RuntimeError("Unexpected tool loop")
                call = dict(id=f"call_{role}_{len(traces[role])}", type="function",
                            function=dict(name=name, arguments=json.dumps(args)))
                message.update(content=None, tool_calls=[call])
                reason = "tool_calls"
            stream = data.get("stream")
            response = dict(id="chatcmpl-mock", created=int(time.time()), model=role,
                            object="chat.completion", choices=[dict(index=0, message=message, finish_reason=reason)])
            if stream:
                if message.get("tool_calls"):
                    call["index"] = 0
                response["object"] += ".chunk"
                response["choices"] = [dict(index=0, delta=message, finish_reason=None)]
                payload = "data: " + json.dumps(response) + "\n\n"
                response["choices"] = [dict(index=0, delta={}, finish_reason=reason)]
                payload += "data: " + json.dumps(response) + "\n\ndata: [DONE]\n\n"
            else:
                payload = json.dumps(response)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
            self.end_headers()
            self.wfile.write(payload.encode())
        except Exception as exc:
            errors.append(str(exc))
            self.send_error(400)


def exercise(server):
    global parent, base
    state.mkdir(mode=0o700)
    for name in ("cache", "installs"):
        if (FIXTURE / name).is_dir():
            (state / name).symlink_to(FIXTURE / name)
    for role in ("default", *ROLES):
        rel = Path(".") if role == "default" else Path("profiles") / role
        dst = state / rel
        dst.mkdir(parents=True, exist_ok=True)
        if role != "default":
            shutil.copytree(FIXTURE / rel / "plugins/ticket-roles", dst / "plugins/ticket-roles")
            shutil.copyfile(FIXTURE / rel / "SOUL.md", dst / "SOUL.md")
            if role == "reviewer":
                skill = Path("skills/devops/sdlc-review")
                shutil.copytree(FIXTURE / rel / skill, dst / skill)
        config = yaml.safe_load((FIXTURE / rel / "config.yaml").read_text())
        if config["model"]["api_key"] != "fixture-only":
            raise ValueError("Run iac/test.yml with its default mock credentials first")
        config["model"] = dict(provider="custom", default=role, api_key="fixture-only",
                               base_url=f"http://127.0.0.1:{server.server_port}/v1")
        (dst / "config.yaml").write_text(yaml.safe_dump(config))
    run("bash", str(ROOT / "iac/demo.sh"))
    base = run("git", "rev-parse", "HEAD", cwd=repo)
    run("hermes", "kanban", "init")
    run("hermes", "kanban", "create", "Mock planning", "--workspace", "dir:" + str(repo),
        "--assignee", "orchestrator", "--body", "Plan a ready.txt file in " + str(repo))
    [(parent,)] = rows("SELECT id FROM tasks")
    # Drive the board to a terminal state: one worker at a time, tolerant of
    # slow, early or hung dispatches. Exact assertions happen once at the end.
    deadline = time.monotonic() + SCENARIO_SECONDS
    while True:
        statuses = dict(rows("SELECT assignee,status FROM tasks"))
        if errors or rows("SELECT 1 FROM task_events WHERE kind='worker_lost'"):
            raise RuntimeError((statuses, errors))
        if statuses and not rows(f"SELECT 1 FROM tasks WHERE status NOT IN ({NOT_TERMINAL_SQL})"):
            break
        if time.monotonic() > deadline:
            raise TimeoutError((statuses, traces, errors))
        try:
            for name in ROLES:
                traces[name].clear()
            output = run("hermes", "kanban", "dispatch", "--max", "1", timeout=DISPATCH_SECONDS)
        except subprocess.TimeoutExpired:
            time.sleep(10)
            continue
        print(output, flush=True)
        if SPAWNED.search(output):
            continue
        if rows("SELECT 1 FROM tasks WHERE status='running'"):
            # A worker this loop did not spawn is active. Let it finish,
            # then resynchronize the scripted state before the next dispatch.
            settle = time.monotonic() + WORKER_SETTLE_SECONDS
            while time.monotonic() < settle and rows("SELECT 1 FROM tasks WHERE status='running'"):
                time.sleep(5)
            for name in ROLES:
                traces[name].clear()
            continue
        time.sleep(2)
    assert not errors, errors
    rounds = {"approve": 1, "rework": 2, "escalate": 3}[scenario]
    assert rows("SELECT count(*) FROM tasks") == [(2,)]
    assert rows("SELECT count(*) FROM task_events WHERE kind='review_requested'") == [(rounds,)]
    assert rows("SELECT count(*) FROM task_events WHERE kind='changes_requested'") == [(rounds - 1,)]
    assert run("git", "rev-parse", "main", cwd=origin) == base
    if scenario == "escalate":
        assert "kanban_block" in traces["reviewer"]
        assert rows("SELECT count(*) FROM tasks WHERE status='blocked'") == [(1,)]
    else:
        assert run("git", "show", "mock/task:ready.txt", cwd=origin) == "ready"
        assert rows("SELECT count(*) FROM tasks WHERE status='done'") == [(2,)]
    assert "review_check" in traces["reviewer"]
    print("Completed", scenario, traces)


def stop_fixture_gateway():
    # Hermes can leave a local owner running beyond the CLI process.
    marker = state / "gateway.pid"
    if not marker.exists():
        return
    record = json.loads(marker.read_text())
    pid = int(record["pid"])
    if record.get("kind") != "hermes-gateway":
        raise RuntimeError("Unexpected gateway marker")
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return
    try:
        process_env = Path(f"/proc/{pid}/environ").read_bytes().split(bytes([0]))
        if f"HOME={home}".encode() not in process_env:
            raise RuntimeError("Refusing to stop a gateway outside this fixture")
        signal.pidfd_send_signal(fd, signal.SIGTERM)
        import select
        if not select.select([fd], [], [], 30)[0]:
            raise TimeoutError("Fixture gateway did not stop")
    except (FileNotFoundError, ProcessLookupError):
        pass
    finally:
        os.close(fd)


if __name__ == "__main__":
    scenario = sys.argv[1] if len(sys.argv) > 1 else "approve"
    with tempfile.TemporaryDirectory() as folder, ThreadingHTTPServer(("127.0.0.1", 0), Mock) as server:
        home = Path(folder)
        state = home / ".hermes"
        db = state / "kanban.db"
        repo = home / "kanban-sandbox"
        origin = home / "kanban-sandbox-origin.git"
        env = dict(HOME=folder, HERMES_HOME=str(state), PATH=os.environ["PATH"], LANG="C.UTF-8")
        traces = {role: [] for role in ROLES}
        errors = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            exercise(server)
        except Exception:
            for log in (state / "kanban/logs").glob("*"):
                if log.is_file():
                    print(log.read_text(errors="replace")[-900:])
            raise
        finally:
            server.shutdown()
            stop_fixture_gateway()
    print("PASS: mock Kanban delivery", scenario)
