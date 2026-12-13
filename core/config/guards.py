"""Per-binding policy. No configuration is loaded from product files."""
from pathlib import Path
import re

KEYS = {"secret_env", "export_dirs", "write_hosts", "client_files", "apply_scripts"}


def validate(policy):
    if not isinstance(policy, dict) or set(policy) - KEYS:
        raise ValueError("Invalid guard policy")
    result = {}
    for key in sorted(KEYS):
        values = policy.get(key, [])
        if not isinstance(values, list) or not all(isinstance(s, str) and s.strip() for s in values):
            raise ValueError("Expected an array of nonempty strings in " + key)
        if key == "write_hosts":
            for value in values:
                re.compile(value)
        if key in {"client_files", "apply_scripts", "export_dirs"}:
            if any(Path(s).anchor or ".." in Path(s).parts or not Path(s).parts for s in values):
                raise ValueError("Paths must stay inside the project")
            values = [Path(s).as_posix() for s in values]
        result[key] = values
    return result
