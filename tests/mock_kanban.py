"""Run real Hermes Kanban workers against a scripted loopback model."""
import json
import signal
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


def run(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd or home, env=env, text=True, timeout=120).strip()


def rows(sql):
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
        return conn.execute(sql).fetchall()


def answer(role, messages):
    calls = [c["function"]["name"] for m in messages if m["role"] == "assistant"
             for c in m.get("tool_calls") or []]
    if "kanban_show" not in calls:
        return "kanban_show", {}
    if role == "orchestrator":
        if "kanban_create" not in calls:
            return "kanban_create", dict(
                assignee="implementer", parents=[parent], workspace_kind="dir",
                workspace_path=str(repo), title="Mock delivery",
                body=f"Create ready.txt in {repo} from main, containing ready. Push mock/task and request review.")
        return "kanban_complete", {"summary": "Planning complete, check ready.txt"}
    if role == "implementer":
        if "terminal" not in calls:
            return "terminal", {"command": "git switch -c mock/task && echo ready > ready.txt && "
                    "grep -qx ready ready.txt && git add ready.txt && git commit -m fixture && "
                    "git push -u origin mock/task && git rev-parse HEAD"}
        sha = run("git", "rev-parse", "HEAD", cwd=repo)
        if sha == base or run("git", "rev-parse", "refs/heads/mock/task", cwd=origin) != sha:
            raise RuntimeError("The mock branch was not published")
        return "kanban_request_review", dict(reviewer="reviewer", summary="Published fixture",
            metadata=dict(branch="mock/task", base="main", commit=sha,
                          tests=[dict(command="grep -qx ready ready.txt", exit_code=0)]))
    if "review_check" not in calls:
        sha = run("git", "rev-parse", "refs/heads/mock/task", cwd=origin)
        return "review_check", {"command": f'test "$(git rev-parse HEAD)" = {sha} && '
                'git diff main...HEAD && grep -qx ready ready.txt && echo VERIFIED_MOCK'}
    if not any("VERIFIED_MOCK" in str(m.get("content")) for m in messages if m["role"] == "tool"):
        raise RuntimeError("Reviewer did not verify the file")
    return "kanban_complete", {"summary": "Approved mock/task after independent check"}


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
            if data.get("tools") and traces[role][-1:] not in (["kanban_complete"], ["kanban_request_review"]):
                name, args = answer(role, data["messages"])
                if name not in [t["function"]["name"] for t in data["tools"]]:
                    raise RuntimeError(f"Missing tool {name}")
                traces[role].append(name)
                print(role, name, flush=True)
                if len(traces[role]) > 6:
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
    for role in ROLES:
        print(run("hermes", "kanban", "dispatch", "--max", "1"), flush=True)
        for _ in range(90):
            tasks = dict(rows("SELECT assignee,status FROM tasks"))
            if errors or "blocked" in tasks.values() or rows("SELECT 1 FROM task_events WHERE kind='worker_lost'"):
                raise RuntimeError((tasks, errors))
            if len(rows("SELECT 1 FROM task_events WHERE kind='worker_result'")) < ROLES.index(role) + 1:
                time.sleep(1)
                continue
            if role == "implementer" and tasks.get("reviewer") == "review":
                break
            if tasks.get(role) == "done":
                break
            time.sleep(1)
        else:
            raise TimeoutError((tasks, traces))
    if errors:
        raise RuntimeError(errors)
    assert tasks == {"orchestrator": "done", "reviewer": "done"}
    assert rows("SELECT count(*) FROM tasks") == [(2,)]
    assert rows("SELECT count(*) FROM task_events WHERE kind='review_requested'") == [(1,)]
    assert run("git", "rev-parse", "main", cwd=origin) == base
    assert run("git", "show", "mock/task:ready.txt", cwd=origin) == "ready"
    assert "review_check" in traces["reviewer"]
    print("Completed", traces)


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
    print("PASS: mock Kanban delivery")
