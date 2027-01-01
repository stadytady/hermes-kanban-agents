"""Live evaluation of the three Kanban roles against a real chat model.

The script works only in a temporary HOME, board and Git repository copied
from an existing fixture. Apart from the shared cache and installs symlinks
it never writes to the fixture or an operational board. Every model request
goes through a loopback proxy that forwards it to an OpenAI-compatible
upstream and records requests, responses, tool calls, token usage and
latency. The recording is also the raw material for later fine-tuning
datasets.

Run it inside the Hermes image/container, for example:

    EVAL_HERMES_FIXTURE=/opt/data \
    /opt/hermes/.venv/bin/python -u /opt/bundle/tests/eval_live.py --runs 3 --out /eval

Upstream: EVAL_MODEL_URL (or MODEL_URL) and EVAL_MODEL_KEY_FILE (default
/run/secrets/model_key). Per-role model IDs: MODEL_ORCHESTRATOR,
MODEL_IMPLEMENTER, MODEL_REVIEWER. The key is sent only to the upstream
provider and is never written to the output directory.

Exit codes: 0 when every run meets the scenario checks, 1 when at least one
run fails them, 2 when at least one run ends with a harness error.
"""
import argparse
import json
import os
from pathlib import Path
import select
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
ROLES = ("orchestrator", "implementer", "reviewer")
SLUGS = {"orchestrator": "orch", "implementer": "impl", "reviewer": "rev"}
TERMINAL = {"done", "blocked", "failed", "cancelled"}
TASK_TITLE = "Live eval planning"


def rows(db, sql, params=()):
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
        return conn.execute(sql, params).fetchall()


def run(cmd, env, cwd=None, check=True, timeout=600):
    proc = subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True, timeout=timeout)
    if check and proc.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed ({proc.returncode}): {(proc.stdout + proc.stderr)[-1500:]}")
    return proc


def usage_tokens(usage):
    usage = usage or {}
    return (usage.get("prompt_tokens") or usage.get("input_tokens") or 0,
            usage.get("completion_tokens") or usage.get("output_tokens") or 0)


def parse_completion(body, content_type):
    """Return usage and assistant tool-call names from JSON or SSE body."""
    text = body.decode("utf-8", "replace")
    usage, calls = None, []
    if "text/event-stream" in (content_type or ""):
        names = {}
        for line in text.splitlines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                chunk = json.loads(payload)
            except ValueError:
                continue
            if not isinstance(chunk, dict):
                continue
            if chunk.get("usage"):
                usage = chunk["usage"]
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                for call in delta.get("tool_calls") or []:
                    fn = call.get("function") or {}
                    index = call.get("index", call.get("id", len(names)))
                    if fn.get("name"):
                        names[index] = names.get(index, "") + fn["name"]
        calls = [names[key] for key in names]
        return usage, calls
    try:
        obj = json.loads(text)
    except ValueError:
        return usage, calls
    usage = obj.get("usage") if isinstance(obj, dict) else None
    for choice in (obj.get("choices") or []) if isinstance(obj, dict) else []:
        message = choice.get("message") or {}
        for call in message.get("tool_calls") or []:
            name = (call.get("function") or {}).get("name")
            if name:
                calls.append(name)
    return usage, calls


class Recorder:
    def __init__(self, upstream_url, api_key, out_path, timeout):
        self.upstream = upstream_url.rstrip("/")
        self.api_key = api_key
        self.out = Path(out_path)
        self.timeout = timeout
        self.lock = threading.Lock()
        self.run_id = None
        self.records = []

    def append(self, record):
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with self.lock:
            self.records.append(record)
            with self.out.open("a", encoding="utf-8") as fh:
                fh.write(line)


def make_handler(recorder):
    class Proxy(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            started = time.time()
            try:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                data = json.loads(raw)
                parts = self.path.strip("/").split("/")
                role = next((name for name, slug in SLUGS.items() if parts and parts[0] == slug), None)
                if role is None or not self.path.endswith("/chat/completions"):
                    self.send_error(404)
                    return
                request = urllib.request.Request(
                    recorder.upstream + "/chat/completions", data=raw, method="POST",
                    headers={"Content-Type": "application/json",
                             "Authorization": "Bearer " + recorder.api_key,
                             "Accept": self.headers.get("Accept", "application/json")})
                status, body, content_type = 200, b"", "application/json"
                try:
                    with urllib.request.urlopen(request, timeout=recorder.timeout) as response:
                        status = response.status
                        body = response.read()
                        content_type = response.headers.get("Content-Type", "application/json")
                except urllib.error.HTTPError as exc:
                    status = exc.code
                    body = exc.read()
                    content_type = exc.headers.get("Content-Type", "text/plain") if exc.headers else "text/plain"
                usage, calls = parse_completion(body, content_type)
                recorder.append(dict(
                    run=recorder.run_id, ts=time.time(), role=role, model=data.get("model"),
                    stream=bool(data.get("stream")), latency_ms=round((time.time() - started) * 1000),
                    status=status, usage=usage, tool_calls=calls, request=data,
                    response=body.decode("utf-8", "replace")))
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:
                recorder.append(dict(run=recorder.run_id, ts=time.time(), role=None, error=repr(exc),
                                     path=self.path, latency_ms=round((time.time() - started) * 1000)))
                try:
                    self.send_error(502, "eval proxy failure")
                except OSError:
                    pass
    return Proxy


def init_demo_repo(repo, origin, env):
    run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], env)
    run(["git", "init", "-q", "-b", "main", str(repo)], env)
    run(["git", "config", "user.name", "Hermes Eval"], env, cwd=repo)
    run(["git", "config", "user.email", "eval@localhost"], env, cwd=repo)
    (repo / "README.md").write_text("# Demo\n\nBuild with cc hello.c -o hello and run ./hello.\n")
    (repo / "hello.c").write_text('#include <stdio.h>\nint main(void) { puts("Hello"); return 0; }\n')
    run(["git", "add", "README.md", "hello.c"], env, cwd=repo)
    run(["git", "commit", "-qm", "Initial eval fixture"], env, cwd=repo)
    run(["git", "remote", "add", "origin", str(origin)], env, cwd=repo)
    run(["git", "push", "-qu", "origin", "main"], env, cwd=repo)
    return run(["git", "rev-parse", "HEAD"], env, cwd=repo).stdout.strip()


def prepare_profiles(state, fixture, port, models):
    import yaml
    for name in ("cache", "installs"):
        if (fixture / name).is_dir():
            (state / name).symlink_to(fixture / name)
    for role in ("default", *ROLES):
        rel = Path(".") if role == "default" else Path("profiles") / role
        dst = state / rel
        dst.mkdir(parents=True, exist_ok=True)
        if role != "default":
            shutil.copytree(fixture / rel / "plugins/ticket-roles", dst / "plugins/ticket-roles")
            shutil.copyfile(fixture / rel / "SOUL.md", dst / "SOUL.md")
            skill = Path("skills/devops/sdlc-review")
            if (fixture / rel / skill).is_dir():
                shutil.copytree(fixture / rel / skill, dst / skill)
        config = yaml.safe_load((fixture / rel / "config.yaml").read_text())
        model_role = "orchestrator" if role == "default" else role
        config["model"] = dict(provider="custom", default=models[model_role], api_key="eval-loopback",
                               base_url=f"http://127.0.0.1:{port}/{SLUGS[model_role]}/v1")
        (dst / "config.yaml").write_text(yaml.safe_dump(config))


def stop_fixture_gateway(state, home):
    marker = state / "gateway.pid"
    if not marker.exists():
        return
    record = json.loads(marker.read_text())
    pid = int(record["pid"])
    if record.get("kind") != "hermes-gateway":
        raise RuntimeError("Unexpected gateway marker")
    try:
        fd = os.pidfd_open(pid)
    except (ProcessLookupError, AttributeError):
        return
    try:
        process_env = Path(f"/proc/{pid}/environ").read_bytes().split(bytes([0]))
        if f"HOME={home}".encode() not in process_env:
            raise RuntimeError("Refusing to stop a gateway outside the eval fixture")
        signal.pidfd_send_signal(fd, signal.SIGTERM)
        if not select.select([fd], [], [], 30)[0]:
            raise TimeoutError("Eval fixture gateway did not stop")
    except (FileNotFoundError, ProcessLookupError):
        pass
    finally:
        os.close(fd)


def grade(db, origin, base, recorder, run_id, dispatches, wall, dispatch_errors):
    tasks = rows(db, "SELECT id, assignee, status, title FROM tasks")
    events = rows(db, "SELECT task_id, kind FROM task_events")
    calls = [name for record in recorder.records if record.get("run") == run_id
             for name in record.get("tool_calls") or []]
    refs = run(["git", "for-each-ref", "--format=%(objectname) %(refname:short)", "refs/heads"],
               os.environ.copy(), cwd=origin).stdout.splitlines()
    branches = dict(line.split(" ", 1)[::-1] for line in refs if line.strip())
    main_sha = branches.get("main")
    others = {name: sha for name, sha in branches.items() if name != "main"}
    contents = {}
    for name in others:
        shown = subprocess.run(["git", "show", f"{name}:ready.txt"], cwd=origin, capture_output=True)
        contents[name] = shown.stdout if shown.returncode == 0 else None
    parent_done = any(title == TASK_TITLE and status == "done" for _, _, status, title in tasks)
    child_done = any(title != TASK_TITLE and status == "done" for _, _, status, title in tasks)
    artifact_ok = len(others) == 1 and next(iter(contents.values())) == b"ready\n"
    main_unchanged = main_sha == base
    used_review_check = "review_check" in calls
    review_requests = sum(1 for _, kind in events if kind == "review_requested")
    changes_requested = sum(1 for _, kind in events if kind == "changes_requested")
    stats = {}
    for role in ROLES:
        mine = [record for record in recorder.records if record.get("run") == run_id and record.get("role") == role]
        prompt = sum(usage_tokens(record.get("usage"))[0] for record in mine)
        completion = sum(usage_tokens(record.get("usage"))[1] for record in mine)
        stats[role] = dict(calls=len(mine), failed_calls=sum(1 for record in mine if record.get("status", 0) >= 400 or "error" in record),
                           latency_ms=sum(record.get("latency_ms", 0) for record in mine),
                           prompt_tokens=prompt, completion_tokens=completion,
                           tool_calls=sum(len(record.get("tool_calls") or []) for record in mine))
    success = parent_done and child_done and artifact_ok and main_unchanged and review_requests >= 1 and used_review_check
    return dict(
        run=run_id, success=success, false_approve=child_done and not (artifact_ok and used_review_check),
        parent_done=parent_done, child_done=child_done, artifact_ok=artifact_ok, main_unchanged=main_unchanged,
        used_review_check=used_review_check, review_requests=review_requests, changes_requested=changes_requested,
        dispatches=dispatches, wall_seconds=round(wall, 1), dispatch_errors=dispatch_errors,
        tasks=[dict(id=task_id, assignee=assignee, status=status, title=title) for task_id, assignee, status, title in tasks],
        branches=others, role_stats=stats)


def exercise(folder, fixture, port, recorder, args, models):
    state = folder / ".hermes"
    state.mkdir(mode=0o700)
    home = folder
    env = dict(HOME=str(home), HERMES_HOME=str(state), PATH=os.environ["PATH"], LANG="C.UTF-8")
    db = state / "kanban.db"
    repo = home / "kanban-sandbox"
    origin = home / "kanban-sandbox-origin.git"
    prepare_profiles(state, fixture, port, models)
    base = init_demo_repo(repo, origin, env)
    run(["hermes", "kanban", "init"], env, cwd=home)
    body = (f"Plan a change in the repository {repo} (base branch main). "
            "The result is the file ready.txt at the repository root containing exactly one line: ready, "
            "followed by a single LF, with no other bytes. This is a behavior-neutral fixture, so assign risk MEDIUM. "
            "The implementation must be published on a branch named eval/task and pass review. Planning only is yours.")
    run(["hermes", "kanban", "create", TASK_TITLE, "--workspace", "dir:" + str(repo),
         "--assignee", "orchestrator", "--body", body], env, cwd=home)
    started = time.time()
    deadline = started + args.scenario_timeout
    dispatches = 0
    errors = []
    statuses = {}
    while time.time() < deadline:
        statuses = dict(rows(db, "SELECT assignee, status FROM tasks"))
        if rows(db, "SELECT 1 FROM task_events WHERE kind='worker_lost'"):
            raise RuntimeError("A worker was lost: " + repr(statuses))
        pending = rows(db, "SELECT count(*) FROM tasks WHERE status NOT IN "
                           f"({','.join('?' * len(TERMINAL))})", tuple(TERMINAL))[0][0]
        if statuses and not pending:
            break
        if dispatches >= args.max_dispatches:
            break
        try:
            proc = run(["hermes", "kanban", "dispatch", "--max", "1"], env, cwd=home, check=False,
                       timeout=args.dispatch_timeout)
        except subprocess.TimeoutExpired as exc:
            dispatches += 1
            streams = "".join(part.decode("utf-8", "replace") if isinstance(part, bytes) else (part or "")
                              for part in (exc.stdout, exc.stderr))
            errors.append(dict(dispatches=dispatches, returncode="timeout",
                               tail=(streams or str(exc))[-500:]))
            break
        dispatches += 1
        if proc.returncode != 0:
            errors.append(dict(dispatches=dispatches, returncode=proc.returncode,
                               tail=(proc.stdout + proc.stderr)[-500:]))
            break
    wall = time.time() - started
    return grade(db, origin, base, recorder, recorder.run_id, dispatches, wall, errors)


def run_once(folder, fixture, port, recorder, args, models):
    state = folder / ".hermes"
    home = folder
    try:
        return exercise(folder, fixture, port, recorder, args, models)
    finally:
        try:
            stop_fixture_gateway(state, home)
        except Exception as exc:
            print("warning: gateway cleanup:", exc, file=sys.stderr, flush=True)


def print_summary(results, out_path):
    print("\nrun                         outcome  rounds  false_approve  wall_s  calls(o/i/r)  tokens_in/out")
    for item in results:
        stats = item.get("role_stats", {})
        calls = "/".join(str(stats.get(role, {}).get("calls", 0)) for role in ROLES)
        tin = sum(stats.get(role, {}).get("prompt_tokens", 0) for role in ROLES)
        tout = sum(stats.get(role, {}).get("completion_tokens", 0) for role in ROLES)
        outcome = "ok" if item.get("success") else "FAIL"
        rounds = item.get("review_requests", "-")
        false_approve = item.get("false_approve", "-")
        wall = "-" if item.get("wall_seconds") is None else item["wall_seconds"]
        print(f"{item['run']:<27} {outcome:<8} {rounds!s:<7} {false_approve!s:<14} {str(wall):<7} "
              f"{calls:<13} {tin}/{tout}")
    ok = sum(1 for item in results if item.get("success"))
    print(f"\n{ok}/{len(results)} runs succeeded. Results: {out_path}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run live Kanban eval against a real model in a disposable fixture.")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--out", type=Path, default=Path(os.environ.get("EVAL_OUT_DIR", "eval-results")))
    parser.add_argument("--provider-url", default=os.environ.get("EVAL_MODEL_URL") or os.environ.get("MODEL_URL"))
    parser.add_argument("--key-file", default=os.environ.get("EVAL_MODEL_KEY_FILE", "/run/secrets/model_key"))
    parser.add_argument("--provider-timeout", type=int, default=1800)
    parser.add_argument("--scenario-timeout", type=int, default=1800)
    parser.add_argument("--dispatch-timeout", type=int, default=1800)
    parser.add_argument("--max-dispatches", type=int, default=12)
    args = parser.parse_args(argv)
    if not args.provider_url:
        parser.error("set EVAL_MODEL_URL or MODEL_URL")
    try:
        key = Path(args.key_file).read_text().strip()
    except OSError as exc:
        parser.error(f"cannot read model key file: {exc}")
    if not key:
        parser.error("empty model key file")
    models = {role: os.environ.get("MODEL_" + role.upper()) for role in ROLES}
    if not all(models.values()):
        parser.error("set MODEL_ORCHESTRATOR, MODEL_IMPLEMENTER and MODEL_REVIEWER")
    fixture_value = os.environ.get("EVAL_HERMES_FIXTURE") or os.environ.get("MOCK_HERMES_FIXTURE")
    if fixture_value:
        fixture = Path(fixture_value)
    elif (ROOT / "iac/.test-home/.hermes").is_dir():
        fixture = ROOT / "iac/.test-home/.hermes"
    elif Path("/opt/data/profiles/reviewer/config.yaml").exists():
        fixture = Path("/opt/data")
    else:
        parser.error("no fixture found; set EVAL_HERMES_FIXTURE to a Hermes home with three profiles")
    fixture = fixture.resolve()
    for role in ROLES:
        if not (fixture / "profiles" / role / "config.yaml").exists():
            parser.error(f"fixture has no profile config for {role}: {fixture}")
    args.out.mkdir(parents=True, exist_ok=True)
    session = time.strftime("%Y%m%d-%H%M%S")
    recorder = Recorder(args.provider_url, key, args.out / "traces.jsonl", args.provider_timeout)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(recorder))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    results = []
    try:
        for index in range(1, args.runs + 1):
            recorder.run_id = f"{session}-r{index:02d}"
            print("running", recorder.run_id, flush=True)
            with tempfile.TemporaryDirectory(prefix="hermes-eval-") as folder:
                try:
                    result = run_once(Path(folder), fixture, server.server_port, recorder, args, models)
                except Exception as exc:
                    result = dict(run=recorder.run_id, success=False, false_approve=False, error=repr(exc),
                                  role_stats={}, wall_seconds=None)
            results.append(result)
            (args.out / "runs").mkdir(exist_ok=True)
            (args.out / "runs" / f"{recorder.run_id}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        server.shutdown()
        server.server_close()
    summary = args.out / f"summary-{session}.json"
    summary.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print_summary(results, summary)
    if any("error" in item for item in results):
        return 2
    return 0 if all(item.get("success") for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
