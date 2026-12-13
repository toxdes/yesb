"""Temporary projects, an in-memory bucket, and in-memory GitHub releases for tests."""

import hashlib
import re
import tempfile
from pathlib import Path

from yesb import __version__
from yesb.config import load_config
from yesb.helpers import images

# Test as a release does, with default deb and rpm helper images.
images.DEFAULT_IMAGES.update(deb="example/apt@sha256:" + "d" * 64, rpm="example/rpm@sha256:" + "e" * 64)


PROJECT_KEYS = re.compile(r'^(description = .*\n|long_description = (?:"""(?:.|\n)*?"""|".*")\n)', re.MULTILINE)


def with_package(toml):
    """toml with [packages.example] stage = "example", holding the package keys snippets write under [project]."""
    if "[packages.example]\n" in toml:
        return toml
    head, _, rest = toml.partition("\n[")
    rest = "\n[" + rest if rest else ""
    moved = "".join(match.group(1) for match in PROJECT_KEYS.finditer(head))
    head = PROJECT_KEYS.sub("", head)
    return f'{head}{rest}\n[packages.example]\nstage = "example"\n{moved}'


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
            f'yesb = "{__version__}"\n\n[project]\nid = "example"\nversion_file = "VERSION"\n' + with_package(toml)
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

    def upload_file(self, path, key, headers=None, progress=None):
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


class MemoryReleases:
    """GitHub releases kept in dicts: tag -> {asset name: bytes}, and tag -> commit."""

    def __init__(self, releases=None, *, tags=None, commits=()):
        self.releases = {tag: dict(assets) for tag, assets in (releases or {}).items()}
        self.tags = dict(tags or {}) | {tag: None for tag in self.releases if tag not in (tags or {})}
        self.commits = set(commits)

    def has_commit(self, sha):
        return sha in self.commits

    def has_tag(self, tag):
        return tag in self.tags

    def assets(self, tag, names):
        if tag not in self.releases:
            return None
        published = self.releases[tag].items()
        return {name: hashlib.sha256(content).hexdigest() for name, content in published if name in names}

    def create_release(self, tag, commit):
        if tag in self.releases:
            raise RuntimeError(f"release {tag} exists")
        if tag not in self.tags:
            if commit not in self.commits:
                raise RuntimeError(f"unknown commit {commit}")
            self.tags[tag] = commit
        self.releases[tag] = {}

    def upload_asset(self, tag, path, progress=None):
        assets = self.releases[tag]
        if Path(path).name in assets:
            raise RuntimeError(f"{tag}/{Path(path).name} exists")
        assets[Path(path).name] = Path(path).read_bytes()
