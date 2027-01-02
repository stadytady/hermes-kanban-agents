import hashlib, json, os, re, subprocess, tempfile, time
from pathlib import Path

ROLE = Path(__file__).resolve().parents[2].name
COMMON = set("kanban_show kanban_list kanban_comment kanban_block kanban_heartbeat kanban_attachments".split())
ALLOWED = {
    "orchestrator": COMMON | {"kanban_create","kanban_complete"},
    "implementer": COMMON | set("kanban_request_review kanban_complete read_file write_file patch search_files terminal process_manage".split()),
    "reviewer": COMMON | {"review_check","kanban_request_changes","kanban_complete"},
}


ANALYSIS = "Analysis only. No file changes, commits, push or review."
RISKS = ("LOW", "MEDIUM", "HIGH")
MAX_FAILURES = 3
SHA = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
EVIDENCE_FILE = "ticket-roles-evidence.jsonl"
DEFAULT_TIMEOUT = 120
DEFAULT_MAX_OUTPUT = 32000


def env_limit(name, default, minimum, maximum):
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def evidence_path():
    return Path(os.environ["HERMES_KANBAN_DB"]).with_name(EVIDENCE_FILE)


def evidence_paths():
    current = evidence_path()
    return [current] + [current.with_name(current.name + suffix) for suffix in (".1", ".2")]


def rotate_evidence():
    # Three chunks total: current, ".1" and ".2" (≈3× limit). The oldest
    # chunk is discarded, so a card must not rely on evidence older than
    # two rotations.
    current = evidence_path()
    older = current.with_name(current.name + ".1")
    oldest = current.with_name(current.name + ".2")
    limit = env_limit("REVIEW_EVIDENCE_MAX_BYTES", 8_000_000, 0, 1_000_000_000)
    try:
        if limit and current.stat().st_size >= limit:
            if older.exists():
                os.replace(older, oldest)
            os.replace(current, older)
    except OSError:
        pass


def record_evidence(task_id, command, exit_code, truncated, output, head):
    record = dict(task_id=task_id, ts=time.time(), command=command, exit_code=exit_code,
                  truncated=truncated, head=head,
                  output_sha256=hashlib.sha256(output.encode(errors="replace")).hexdigest())
    line = (json.dumps(record, ensure_ascii=False) + "\n").encode()
    rotate_evidence()
    try:
        fd = os.open(evidence_path(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
    except OSError as exc:
        raise ValueError(f"Evidence journal is not writable: {exc}") from exc


def load_evidence(task_id):
    runs = []
    for path in evidence_paths():
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict) and record.get("task_id") == task_id:
                runs.append(record)
    return runs


def verify_evidence(task_id, report, submitted):
    runs = load_evidence(task_id)
    require(runs, "No recorded review_check runs for this card")
    unused = list(range(len(runs)))
    for test in report["tests"]:
        candidates = [i for i in unused if runs[i].get("command") == test["command"]
                      and runs[i].get("exit_code") == test["exit_code"]]
        require(candidates,
                "Reported test evidence was not executed through review_check: " + test["command"][:120])
        match = next((i for i in candidates if runs[i].get("head") == submitted["commit"]), None)
        require(match is not None, "Recorded review_check ran against a different commit")
        unused.remove(match)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def text_field(obj, key):
    value = obj.get(key)
    require(isinstance(value, str) and value.strip(), f"Missing text field: {key}")
    return value


def specification(body):
    require(isinstance(body, str), "Missing task body")
    risks = re.findall(r"^Risk: (LOW|MEDIUM|HIGH)[ \t]*$", body, re.M)
    codes = re.findall(r"^(AC-[0-9]{2,}):[ \t]+\S", body, re.M)
    require(len(risks) == 1, "Include exactly one line Risk: LOW, MEDIUM or HIGH")
    require(codes and len(codes) == len(set(codes)), "Use unique lines AC-01: expected behavior")
    return risks[0], set(codes)


def validate_report(report, risk, codes, *, negative=False):
    require(isinstance(report, dict), "Expected structured metadata")
    text_field(report, "branch")
    require(SHA.fullmatch(text_field(report, "commit")), "Full lowercase Git SHA required")
    level = report.get("risk")
    require(level in RISKS and RISKS.index(level) >= RISKS.index(risk), "Risk cannot be downgraded")
    criteria = report.get("criteria")
    require(isinstance(criteria, dict) and set(criteria) == codes, "Cover exactly the ticket AC IDs")
    allowed = ("PASS", "FAIL", "UNVERIFIED") if negative else ("PASS",)
    require(all(v in allowed for v in criteria.values()), "Invalid or unverified criteria")
    tests = report.get("tests")
    require(isinstance(tests, list) and tests, "Provide test evidence")
    for test in tests:
        require(isinstance(test, dict), "Expected a test object")
        text_field(test, "command")
        text_field(test, "result")
        require(type(test.get("exit_code")) is int, "Use an integer exit_code")
        require(negative or test["exit_code"] == 0, "Resolve failed checks before handoff or approval")
    return level


def review_report(report, submitted, risk, codes, verdict):
    negative = verdict != "APPROVE"
    floor = validate_report(submitted, risk, codes)
    level = validate_report(report, floor, codes, negative=negative)
    require(report.get("verdict") == verdict, f"Expected verdict {verdict}")
    for key in ("branch", "commit"):
        require(report[key] == submitted[key], f"{key} differs from latest submission")
    if level != "LOW":
        for key in ("independent", "regression"):
            text_field(report, key)
    if level == "HIGH":
        for key in ("security", "rollback"):
            text_field(report, key)
    findings = report.get("findings")
    require(isinstance(findings, list), "Include findings, even when empty")
    blocker = False
    for finding in findings:
        require(isinstance(finding, dict), "Invalid finding")
        severity = text_field(finding, "severity")
        require(severity in ("CRITICAL", "MAJOR", "MINOR", "SUGGESTION", "NITPICK"), "Unknown severity")
        for key in ("location", "impact", "fix", "verify"):
            text_field(finding, key)
        if severity == "MINOR":
            require(type(finding.get("blocking")) is bool, "Declare whether MINOR is blocking")
        blocks = severity in ("CRITICAL", "MAJOR") or (severity == "MINOR" and finding["blocking"])
        require(not finding.get("blocking") or blocks, "Style alone cannot block acceptance")
        blocker |= blocks
    require(blocker == negative, "Negative verdicts need a blocking finding; approvals must have none")


def transition(role, tool, args):
    import sqlite3
    tid = os.environ.get("HERMES_KANBAN_TASK")
    require(tid and args.get("task_id", tid) == tid, "Use the current dispatched task")
    db = Path(os.environ["HERMES_KANBAN_DB"]).resolve(strict=True)
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
        row = conn.execute("SELECT body FROM tasks WHERE id=? AND assignee=? AND status='running'",
                           (tid, role)).fetchone()
        require(row, "Requires your own running task")
        body = (row[0] or "").replace("\r\n", "\n")
        review = conn.execute(
            "SELECT r.metadata FROM task_events e LEFT JOIN task_runs r "
            "ON r.id=e.run_id AND r.task_id=e.task_id "
            "WHERE e.task_id=? AND e.kind='review_requested' ORDER BY e.id DESC LIMIT 1",
            (tid,)).fetchone()
        failures = conn.execute(
            "SELECT count(*) FROM task_events WHERE task_id=? AND kind='changes_requested'",
            (tid,)).fetchone()[0]
    if role == "orchestrator":
        require(not review, "Only planning cards can be closed here")
        return
    if role == "implementer" and tool == "kanban_complete":
        require(not review and ANALYSIS in body.splitlines(), "Code requires reviewer approval")
        return
    require(ANALYSIS not in body.splitlines(), "Analysis-only task cannot enter code review")
    risk, codes = specification(body)
    if role == "implementer":
        require(args.get("reviewer") == "reviewer", "Route to reviewer")
        text_field(args, "summary")
        report = args.get("metadata")
        validate_report(report, risk, codes)
        text_field(report, "base")
        return
    require(review and review[0], "No recorded submission metadata; block and clarify")
    submitted = json.loads(review[0])
    if tool == "kanban_complete":
        text_field(args, "summary")
        report = args.get("metadata")
        review_report(report, submitted, risk, codes, "APPROVE")
        verify_evidence(tid, report, submitted)
        # Use the same restricted execution path as the reviewer's checks.
        probe = json.loads(run_check({"command": "git rev-parse --verify HEAD && git diff --quiet HEAD --"}, record=False))
        require(probe.get("exit_code") == 0 and probe["output"].strip() == submitted["commit"],
                "Checkout changed or unavailable. Verify the submitted SHA and tracked files.")
    else:
        if tool == "kanban_request_changes":
            require(failures < MAX_FAILURES - 1,
                    "Third failed review: use kanban_block with an ESCALATE report for a human")
            verdict = "REQUEST_CHANGES"
        else:
            require(failures >= MAX_FAILURES - 1, "Escalate after two prior returns")
            verdict = "ESCALATE"
        negative_report = json.loads(text_field(args, "reason"))
        review_report(negative_report, submitted, risk, codes, verdict)
        verify_evidence(tid, negative_report, submitted)


def guard(tool_name="", args=None, **kw):
    a = args or {}
    if tool_name not in ALLOWED.get(ROLE, set()):
        return {"action": "block", "message": f"{ROLE} cannot use {tool_name}"}
    try:
        if tool_name == "kanban_create":
            require(a.get("assignee") == "implementer", "Assign child to implementer")
            body = text_field(a, "body")
            if ANALYSIS not in body.splitlines():
                specification(body.replace("\r\n", "\n"))
        if tool_name in ("kanban_request_review", "kanban_complete", "kanban_request_changes"):
            transition(ROLE, tool_name, a)
        if ROLE == "reviewer" and tool_name == "kanban_block" and str(a.get("reason", "")).lstrip().startswith("{"):
            transition(ROLE, tool_name, a)
        if tool_name == "terminal":
            cmd = str(a.get("command", ""))
            if re.search(r"\bgit\s+(merge\b|push\b[^;&|\n]*(?:\bmain\b|\bmaster\b|--force|--mirror|--all))|\bgh\s+pr\s+merge\b|\bhermes\s+kanban\b", cmd):
                raise ValueError("Disallowed Git or board command")
    except (ValueError, TypeError) as exc:
        return {"action": "block", "message": str(exc)}
    except Exception:
        return {"action": "block", "message": "Could not verify task state. Read the card or report a blocker."}


def run_check(args, record=True, **kw):
    try:
        if ROLE != "reviewer" or not os.environ.get("HERMES_KANBAN_TASK"):
            raise ValueError("Requires an assigned review")
        repo = Path(os.environ["HERMES_KANBAN_WORKSPACE"]).resolve(strict=True)
        home = Path.home()
        if repo in (home, Path("/")) or not (repo/".git").exists():
            raise ValueError("Expected a Git checkout")
        paths = {repo,Path("/usr")}
        dot = repo/".git"
        if dot.is_file():
            gitdir = (repo/dot.read_text().strip().removeprefix("gitdir: ")).resolve(strict=True)
            if gitdir.parent.name!="worktrees" or gitdir.parent.parent.name!=".git":
                raise ValueError("Unsupported Git layout")
            paths.add(gitdir.parent.parent)
        if repo == home/"kanban-sandbox" and (home/"kanban-sandbox-origin.git").is_dir():
            paths.add(home/"kanban-sandbox-origin.git")
        timeout = env_limit("REVIEW_CHECK_TIMEOUT_SECONDS", DEFAULT_TIMEOUT, 5, 300)
        max_output = env_limit("REVIEW_CHECK_MAX_OUTPUT_BYTES", DEFAULT_MAX_OUTPUT, 1024, 262144)
        cpu_limit = max(1, timeout - 10)
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(PATH="/usr/bin:/bin",HOME=tmp,TMPDIR=tmp,LC_ALL="C.UTF-8",GIT_OPTIONAL_LOCKS="0",PYTHONDONTWRITEBYTECODE="1")
            cmd = ["/usr/bin/setpriv","--no-new-privs","--landlock-access","fs"]
            ro = "execute,read-file,read-dir"
            for path in paths:
                cmd.extend(["--landlock-rule",f"path-beneath:{ro}:{path}"])
            cmd.extend(["--landlock-rule","path-beneath:read-file,write-file:/dev/null",
                        "--landlock-rule",f"path-beneath:{ro},write-file,remove-dir,remove-file,make-dir,make-reg,make-sym,refer,truncate:{tmp}",
                        "/usr/bin/python3","-I",str(Path(__file__).with_name("check.py"))])
            # Load the helper before entering the restricted filesystem.
            cmd[-1:] = ["-c",Path(__file__).with_name("check.py").read_text(),args["command"],str(cpu_limit)]
            with tempfile.TemporaryFile() as output:
                proc = subprocess.Popen(cmd,cwd=repo,env=env,stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.STDOUT,start_new_session=True)
                try:
                    status = proc.wait(timeout=timeout)
                finally:
                    if proc.poll() is None:
                        os.killpg(proc.pid,9)
                        proc.wait()
                output.seek(0)
                data = output.read(max_output+1)
                text = data[:max_output].decode(errors="replace")
                truncated = len(data) > max_output
                if record:
                    try:
                        head = subprocess.check_output(["git","rev-parse","--verify","HEAD"],cwd=repo,text=True,stderr=subprocess.DEVNULL).strip()
                    except Exception as exc:
                        raise ValueError(f"Cannot record evidence: HEAD is unavailable in the checkout: {exc}")
                    record_evidence(os.environ["HERMES_KANBAN_TASK"],args["command"],status,truncated,text,head)
                return json.dumps(dict(exit_code=status,output=text,truncated=truncated))
    except Exception as exc:
        return json.dumps({"error":str(exc)})

def register(ctx):
    ctx.register_hook("pre_tool_call",guard)
    if ROLE == "reviewer":
        ctx.register_tool(name="review_check",toolset="ticket_checks",schema={
            "name":"review_check","description":"Inspect Git, read source and run offline tests. Repository is read-only. Write builds to $TMPDIR. One command per call; the deployment sets the time limit (120s by default).",
            "parameters":{"type":"object","properties":{"command":{"type":"string"}},"required":["command"]}
        },handler=run_check)
