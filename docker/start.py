"""Initialize the three managed profiles, then hand PID 1 to Gateway."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import yaml

root = Path('/opt/bundle')
sys.path.insert(0, str(root / "iac"))
from merge_config import apply

os.umask(0o077)
state = Path(os.environ["HERMES_HOME"])
fixture = os.getenv("HERMES_FIXTURE") == "1"
if fixture:
    url, key = "http://127.0.0.1:1/v1", "fixture-only"
else:
    url = os.environ["MODEL_URL"]
    key = Path("/run/secrets/model_key").read_text().strip()
    if not key:
        raise SystemExit("Empty model credential")

for role in ("default", "orchestrator", "implementer", "reviewer"):
    if role == "default":
        profile = state
        settings = {"kanban": {"dispatch_in_gateway": True, "dispatch_interval_seconds": 60}}
    else:
        profile = state / "profiles" / role
        if not (profile / "config.yaml").exists():
            subprocess.run(["hermes", "profile", "create", role, "--no-alias", "--no-credentials"], check=True)
        source = root / "profiles" / role
        settings = yaml.safe_load((source / "config.example.yaml").read_text())
        shutil.copyfile(source / "SOUL.md", profile / "SOUL.md")
        shutil.copytree(root / "plugins/ticket-roles", profile / "plugins/ticket-roles", dirs_exist_ok=True)
    name = "orchestrator" if role == "default" else role
    model = "demo" if fixture else os.environ["MODEL_" + name.upper()]
    settings["model"] = dict(default=model, provider="custom", base_url=url, api_key=key)
    apply(profile / "config.yaml", settings)

subprocess.run(["hermes", "kanban", "init"], check=True)
os.execvp("hermes", ["hermes", "gateway", "run", "--external-supervisor", "--listen", "127.0.0.1:9119"])
