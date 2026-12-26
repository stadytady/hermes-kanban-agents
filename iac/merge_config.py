"""Apply managed fields without rewriting Hermes-generated YAML on every pass."""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

import yaml


def merge(current, desired):
    result = dict(current) if isinstance(current, dict) else {}
    for key, value in desired.items():
        result[key] = merge(result.get(key), value) if isinstance(value, dict) else value
    return result


def apply(path, desired):
    if path.is_symlink():
        raise ValueError("Expected a regular config file")
    current = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    updated = merge(current, desired)
    if current == updated:
        if stat.S_IMODE(path.stat().st_mode) == 0o600:
            return "unchanged"
        path.chmod(0o600)
        return "permissions"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
        try:
            yaml.safe_dump(updated, out, sort_keys=False, allow_unicode=True)
            out.flush()
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)
    return "settings"


if __name__ == "__main__":
    print(apply(Path(sys.argv[1]), json.load(sys.stdin)))
