"""Environment files and required variables."""

import os
import sys
from pathlib import Path


def load_env_file(path):
    """Load KEY=VALUE lines without replacing variables already set."""
    env_file = Path(path)
    if not env_file.is_file():
        raise RuntimeError(f"{path}: not found")
    loaded = 0
    for lineno, raw in enumerate(env_file.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            print(f"warning: {path}:{lineno}: not KEY=VALUE; skipped", file=sys.stderr)
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key not in os.environ:
            os.environ[key] = value.strip()
            loaded += 1
    print(f"Loaded {loaded} variable(s) from {path}")


def require_env(*names):
    """Return the named variables, failing when any is unset or empty."""
    missing = [name for name in names if not os.environ.get(name)]
    if missing:
        raise RuntimeError(f"missing environment variable(s): {', '.join(missing)}; set them or pass --env FILE")
    return {name: os.environ[name] for name in names}
