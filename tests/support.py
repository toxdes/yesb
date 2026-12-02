"""Temporary projects and an in-memory bucket for tests."""

import tempfile
from pathlib import Path

from yesb import __version__
from yesb.config import load_config


class Project:
    """A throwaway project directory holding release.toml and VERSION."""

    def __init__(self, test, toml, *, version="1.2.3", files=None):
        directory = tempfile.TemporaryDirectory()
        test.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "VERSION").write_text(version + "\n")
        for name, content in (files or {}).items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode() if isinstance(content, str) else content)
        (self.root / "release.toml").write_text(
            f'yesb = "{__version__}"\n\n[project]\nid = "example"\nversion_file = "VERSION"\n' + toml
        )

    def config(self):
        return load_config(self.root / "release.toml")


class MemoryBucket:
    """Object storage kept in a dict: key -> bytes."""

    def __init__(self, objects=None):
        self.objects = dict(objects or {})
        self.name = "memory"

    def list(self, prefix, *, suffix=None):
        prefix = prefix.strip("/") + "/"
        return [key for key in self.objects if key.startswith(prefix) and (suffix is None or key.endswith(suffix))]

    def upload_file(self, path, key, headers=None):
        self.objects[key] = Path(path).read_bytes()

    def read_text_optional(self, key):
        return self.objects[key].decode() if key in self.objects else None

    def download_optional(self, key, path):
        if key not in self.objects:
            return False
        Path(path).write_bytes(self.objects[key])
        return True

    def delete(self, keys):
        for key in keys:
            self.objects.pop(key, None)

    def lock(self, key):
        return lambda: None
