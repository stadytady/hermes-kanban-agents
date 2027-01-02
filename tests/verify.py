import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import tempfile

from hermes_cli.plugins import discover_plugins, get_pre_tool_call_block_message as block
from tools.registry import registry

role = Path(os.environ["HERMES_HOME"]).name
discover_plugins()
with tempfile.TemporaryDirectory() as t:
    db = t + "/test.db"
    repo = Path(t) / "checkout"
    os.environ.update(HERMES_KANBAN_TASK="probe", HERMES_KANBAN_DB=db, HERMES_KANBAN_WORKSPACE=str(repo))
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "probe.c").write_text("int main(void){return 0;}")
    subprocess.run(["git", "add", "probe.c"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@localhost",
                    "commit", "-qm", "test"], cwd=repo, check=True)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    body = "Risk: MEDIUM\nAC-01: compiles"
    analysis = "Analysis only. No file changes, commits, push or review."
    c = sqlite3.connect(db)
    c.executescript("""
        CREATE TABLE tasks(id,assignee,status,body);
        CREATE TABLE task_events(id INTEGER PRIMARY KEY,task_id,kind,run_id);
        CREATE TABLE task_runs(id,task_id,metadata);
    """)
    c.execute("INSERT INTO tasks VALUES(?,?,?,?)", ("probe",role,"running",body))
    c.commit()
    assert bool(block("kanban_complete", {})) == (role != "orchestrator")
    assert block("kanban_complete", {"task_id": "other"})
    c.execute("UPDATE tasks SET body=?", (analysis,))
    c.commit()
    assert bool(block("kanban_complete", {})) == (role == "reviewer")
    c.execute("UPDATE tasks SET body=?", (body,))
    c.commit()
    assert block("terminal", {"command": "git push origin main"})
    assert block("terminal", {"command": "git merge feature"})
    assert bool(block("terminal", {"command": "git push -u origin task/topic"})) == (role != "implementer")
    for cmd in ("git push origin HEAD:main", "git push --force origin task", "git push origin task main",
                "git push origin :main", "git merge origin/main", "git merge --no-ff task", "gh pr merge 1"):
        assert block("terminal", {"command": cmd}), cmd
    assert bool(block("terminal", {"command": "git push -u origin refs/heads/task/topic"})) == (role != "implementer")
    for value in (body, analysis):
        assert bool(block("kanban_create", {"assignee":"implementer","body":value})) == (role != "orchestrator")
    for value in ("code", body+"\nAC-01: duplicate", "Risk: LOW"):
        assert block("kanban_create", {"assignee":"implementer","body":value})
    submitted = dict(branch="test",base="main",commit=sha,risk="MEDIUM",criteria={"AC-01":"PASS"},
                     tests=[dict(command="cc probe.c",result="compiled",exit_code=0)])
    def handoff(**changes):
        return block("kanban_request_review",dict(reviewer="reviewer",summary="Built",metadata=submitted | changes))
    assert bool(handoff()) == (role != "implementer")
    for bad in (dict(tests=[]),dict(tests=[dict(command="cc",exit_code=1,result="failed")]),
                dict(risk="LOW"),dict(criteria={}),dict(commit="short"),dict(criteria={"AC-01":"FAIL"})):
        assert handoff(**bad)
    c.execute("INSERT INTO task_runs VALUES(1,'probe',?)", (json.dumps(submitted),))
    c.execute("INSERT INTO task_events VALUES(1,'probe','review_requested',1)")
    c.commit()
    assert block("kanban_complete", {})
    finding = dict(severity="MAJOR",location="probe.c:1",impact="unexpected output",fix="remove output",verify="run")
    report = submitted | dict(verdict="APPROVE",independent="extra build",regression="checked output",findings=[])
    def approve(**changes):
        return block("kanban_complete",dict(summary="Reviewed",metadata=report | changes))
    # Before any review_check run there is no evidence to cite, even for a valid report.
    assert approve()
    for bad in (dict(independent=""),dict(regression=""),dict(findings=[finding]),dict(commit="b"*40),
                dict(criteria={"AC-01":"UNVERIFIED"}),dict(branch="other"),dict(risk="HIGH")):
        assert approve(**bad)
    if role == "reviewer":
        check = registry.get_entry("review_check").handler
        (Path(t)/"outside").write_text("fixture")
        build_cmd = 'git status --short && cc probe.c -o "$TMPDIR/probe" && "$TMPDIR/probe"'
        probe_cmd = 'test -r probe.c && ! ( : >> probe.c ) && ! ( : >> .git/HEAD ) && ! cat ../outside'
        network_cmd = "python3 -I -S -c 'import socket; socket.socket()'"
        fail_cmd = 'cmp probe.c /dev/null'
        evidence = Path(db).with_name("ticket-roles-evidence.jsonl")
        assert not evidence.exists()
        no_evidence = report | dict(verdict="REQUEST_CHANGES", criteria={"AC-01":"FAIL"}, findings=[finding])
        assert block("kanban_request_changes", dict(reason=json.dumps(no_evidence)))
        for cmd in (build_cmd, probe_cmd):
            res = json.loads(check({"command":cmd}))
            assert res.get("exit_code") == 0, res
        res = json.loads(check({"command":network_cmd}))
        assert res.get("exit_code") and "PermissionError" in res["output"], res
        failed = json.loads(check({"command":fail_cmd}))
        assert failed.get("exit_code") == 1, failed
        records = [json.loads(line) for line in evidence.read_text().splitlines()]
        assert [(r["command"], r["exit_code"], r["head"], r["truncated"]) for r in records] == [
            (build_cmd, 0, sha, False), (probe_cmd, 0, sha, False),
            (network_cmd, res["exit_code"], sha, False), (fail_cmd, 1, sha, False)], records
        assert stat.S_IMODE(evidence.stat().st_mode) == 0o600
        os.environ["REVIEW_CHECK_MAX_OUTPUT_BYTES"] = "1024"
        try:
            capped = json.loads(check({"command":"python3 -I -S -c 'print(\"x\"*4000)'"}))
        finally:
            del os.environ["REVIEW_CHECK_MAX_OUTPUT_BYTES"]
        assert capped.get("exit_code") == 0 and capped.get("truncated") is True and len(capped["output"]) == 1024, capped
        # A journal that exceeds the configured limit rotates to ".1"; older
        # evidence must stay valid for verification after the rotation.
        os.environ["REVIEW_EVIDENCE_MAX_BYTES"] = "1024"
        try:
            res = json.loads(check({"command": probe_cmd}))
        finally:
            del os.environ["REVIEW_EVIDENCE_MAX_BYTES"]
        assert res.get("exit_code") == 0, res
        rotated = evidence.with_name(evidence.name + ".1")
        assert rotated.exists() and evidence.read_text().count("\n") == 1, evidence.read_text()
        good_tests = [dict(command=build_cmd, result="compiled and ran", exit_code=0),
                      dict(command=probe_cmd, result="checkout unchanged", exit_code=0)]
        fail_tests = [dict(command=fail_cmd, result="probe.c differs from /dev/null", exit_code=1)]
        report = report | dict(tests=good_tests)
        def reject(verdict="REQUEST_CHANGES", severity="MAJOR", tests=None):
            body = report | dict(verdict=verdict, criteria={"AC-01":"FAIL"},
                                 findings=[finding | dict(severity=severity)],
                                 tests=fail_tests if tests is None else tests)
            return dict(reason=json.dumps(body))
        assert not approve()
        assert approve(tests=[dict(command="echo invented", result="ok", exit_code=0)])
        assert approve(tests=[dict(command=build_cmd, result="forged code", exit_code=1)])
        assert approve(tests=[good_tests[0], good_tests[0]])
        assert approve(tests=[dict(command=probe_cmd, result="wrong code", exit_code=1)])
        assert not approve(risk="HIGH",security="checked",rollback="revert")
        assert not block("kanban_request_changes", reject())
        assert block("kanban_request_changes", reject(tests=[dict(command="echo never-run", result="x", exit_code=1)]))
        assert block("kanban_request_changes", reject(tests=[dict(command=build_cmd, result="forged", exit_code=1)]))
        assert block("kanban_request_changes", reject(severity="NITPICK"))
        assert not block("kanban_block", {"reason":"Missing dependency"})
        assert block("kanban_block", reject("ESCALATE"))
        for i in (1,2):
            c.execute("INSERT INTO task_events(task_id,kind) VALUES('probe','changes_requested')")
            c.commit()
            assert bool(block("kanban_request_changes", reject())) == (i == 2)
        assert not block("kanban_block", reject("ESCALATE"))
        assert not approve()
        (repo / "probe.c").write_text("changed")
        assert approve()
        (repo / "probe.c").write_text("int main(void){return 0;}")
        # Evidence is bound to the commit it was gathered on: a newer submission cannot reuse it.
        c.execute("INSERT INTO task_runs VALUES(2,'probe',?)", (json.dumps(submitted | dict(commit="a"*40)),))
        c.execute("INSERT INTO task_events(task_id,kind,run_id) VALUES('probe','review_requested',2)")
        c.commit()
        assert approve() and approve(commit="a"*40)
    else:
        def reject(verdict="REQUEST_CHANGES", severity="MAJOR"):
            return dict(reason=json.dumps(report | dict(verdict=verdict,criteria={"AC-01":"FAIL"},
                                                         findings=[finding | dict(severity=severity)])))
        assert block("kanban_request_changes", reject())
        assert block("kanban_request_changes", reject(severity="NITPICK"))
    c.execute("UPDATE tasks SET assignee='foreign'")
    c.commit()
    assert approve()
    c.close()
    print("role tests OK",role)
