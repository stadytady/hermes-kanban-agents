import json, os, re, subprocess, tempfile
from pathlib import Path

ROLE = Path(__file__).resolve().parents[2].name
COMMON = set("kanban_show kanban_list kanban_comment kanban_block kanban_heartbeat kanban_attachments".split())
ALLOWED = {
    "orchestrator": COMMON | {"kanban_create","kanban_complete"},
    "implementer": COMMON | set("kanban_request_review kanban_complete read_file write_file patch search_files terminal process_manage".split()),
    "reviewer": COMMON | {"review_check","kanban_request_changes","kanban_complete"},
}

def allow_complete():
    import sqlite3
    tid = os.environ.get("HERMES_KANBAN_TASK")
    db = Path(os.environ["HERMES_KANBAN_DB"]).resolve(strict=True)
    with sqlite3.connect(db.as_uri()+"?mode=ro", uri=True) as conn:
        row = conn.execute("select body from tasks where id=? and assignee=? and status='running'",(tid,ROLE)).fetchone()
        if not row:
            return False
        review = conn.execute("select 1 from task_events where task_id=? and kind='review_requested'",(tid,)).fetchone()
        if ROLE == "reviewer":
            return bool(review)
        if ROLE == "implementer":
            return not review and "Analysis only. No file changes, commits, push or review." in (row[0] or "").splitlines()
        return not review

def guard(tool_name="", args=None, **kw):
    a = args or {}
    ok = tool_name in ALLOWED.get(ROLE,set())
    if tool_name == "kanban_create":
        ok = ok and a.get("assignee") == "implementer"
    if tool_name == "kanban_request_review":
        ok = ok and a.get("reviewer") == "reviewer"
    if tool_name == "kanban_complete":
        try:
            ok = ok and allow_complete()
        except Exception:
            ok = False
    if tool_name == "terminal":
        cmd = str(a.get("command",""))
        if re.search(r"\bgit\s+(merge\b|push\b[^;&|\n]*(?:\bmain\b|\bmaster\b|--force|--mirror|--all))|\bgh\s+pr\s+merge\b|\bhermes\s+kanban\b",cmd):
            ok = False
    if not ok:
        return {"action":"block","message":f"{ROLE} cannot use {tool_name} for this operation. Follow SOUL.md."}

def run_check(args, **kw):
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
            cmd[-1:] = ["-c",Path(__file__).with_name("check.py").read_text(),args["command"]]
            with tempfile.TemporaryFile() as output:
                proc = subprocess.Popen(cmd,cwd=repo,env=env,stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.STDOUT,start_new_session=True)
                try:
                    status = proc.wait(timeout=120)
                finally:
                    if proc.poll() is None:
                        os.killpg(proc.pid,9)
                        proc.wait()
                output.seek(0)
                data = output.read(32001)
                return json.dumps(dict(exit_code=status,output=data[:32000].decode(errors="replace"),truncated=len(data)>32000))
    except Exception as exc:
        return json.dumps({"error":str(exc)})

def register(ctx):
    ctx.register_hook("pre_tool_call",guard)
    if ROLE == "reviewer":
        ctx.register_tool(name="review_check",toolset="ticket_checks",schema={
            "name":"review_check","description":"Inspect Git, read source and run offline tests. Repository is read-only. Write builds to $TMPDIR. 120s per call.",
            "parameters":{"type":"object","properties":{"command":{"type":"string"}},"required":["command"]}
        },handler=run_check)
