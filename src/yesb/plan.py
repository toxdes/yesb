"""Publication plans: what a target would change, and applying it.

Planning reads remote state and may build files locally, but never writes
remotely. Only apply() writes.
"""

import enum
import functools
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from yesb.github import GitHub
from yesb.process import run
from yesb.storage import Bucket


class Change(enum.Enum):
    ADD = "+"
    CHANGE = "~"
    DELETE = "-"
    KEEP = "="


@dataclass(frozen=True)
class Upload:
    key: str
    path: Path
    change: Change
    headers: Mapping[str, str] = field(default_factory=dict)
    note: str = ""

    @property
    def label(self):
        return f"{self.key}  {self.note}" if self.note else self.key


@dataclass(frozen=True)
class Delete:
    key: str
    change: Change = Change.DELETE

    @property
    def label(self):
        return self.key


@dataclass(frozen=True)
class GitPush:
    """Commit files to a cloned repository and push the branch."""

    label: str
    checkout: Path
    branch: str
    files: Mapping[str, str]
    message: str
    change: Change
    author: str | None = None


@dataclass(frozen=True)
class Command:
    label: str
    argv: tuple[str, ...]
    change: Change


@dataclass(frozen=True)
class CreateRelease:
    """Create the release tagged tag. commit is set when the tag is missing and must be created there."""

    tag: str
    commit: str | None
    change: Change = Change.ADD

    @property
    def label(self):
        return f"release {self.tag}" + (f" (new tag at {self.commit[:12]})" if self.commit else "")


@dataclass(frozen=True)
class UploadAsset:
    tag: str
    path: Path
    change: Change

    @property
    def label(self):
        return f"{self.tag}/{self.path.name}"


@dataclass
class Plan:
    target: str
    actions: list = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)

    @property
    def changed(self):
        return any(action.change is not Change.KEEP for action in self.actions)


class Context:
    """What a planner may use: config, a scratch directory, the bucket, and the release host."""

    def __init__(self, config, workdir, *, allow_unsigned=False, bucket=None, releases=None):
        self.config = config
        self.workdir = Path(workdir)
        self.allow_unsigned = allow_unsigned
        self._bucket = bucket
        self._releases = releases

    @functools.cached_property
    def bucket(self):
        return self._bucket or Bucket.from_env()

    @functools.cached_property
    def releases(self):
        return self._releases or GitHub.from_env(self.config.github.repository)


def tree_uploads(root, manifest, existing, *, order, headers, immutable):
    """Upload actions for a staged tree whose files exactly match manifest.

    Immutable objects that already exist are kept; other existing objects
    are replaced.
    """
    actual = set()
    for path in Path(root).rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise RuntimeError("refusing to upload nonregular repository entries")
        if path.is_file():
            actual.add(path.relative_to(root).as_posix())
    if actual != set(manifest):
        raise RuntimeError("staged repository differs from the approved publication manifest")
    uploads = []
    for key in sorted(actual, key=lambda key: (order(Path(key)), key)):
        if key not in existing:
            change = Change.ADD
        elif immutable(Path(key)):
            change = Change.KEEP
        else:
            change = Change.CHANGE
        uploads.append(Upload(key, Path(root) / key, change, headers(Path(key))))
    return uploads


def render(plan, *, verbose=False):
    lines = [plan.target]
    lines += [f"  ! {blocker}" for blocker in plan.blockers]
    shown = [action for action in plan.actions if verbose or action.change is not Change.KEEP]
    lines += [f"  {action.change.value} {action.label}" for action in shown]
    if not plan.blockers and not shown:
        lines.append("  (no changes)")
    return "\n".join(lines)


def apply(plan, context):
    if plan.blockers:
        raise RuntimeError(f"{plan.target}: plan is blocked: {'; '.join(plan.blockers)}")
    deletes = []
    for action in plan.actions:
        if action.change is Change.KEEP:
            continue
        if not isinstance(action, Delete) and deletes:
            context.bucket.delete(deletes)
            deletes = []
        match action:
            case Upload():
                context.bucket.upload_file(action.path, action.key, action.headers)
            case Delete():
                deletes.append(action.key)
            case GitPush():
                _push(action)
            case Command():
                run(list(action.argv))
            case CreateRelease():
                context.releases.create_release(action.tag, action.commit)
            case UploadAsset():
                context.releases.upload_asset(action.tag, action.path)
            case _:
                raise TypeError(f"unknown plan action: {action!r}")
    if deletes:
        context.bucket.delete(deletes)


def _push(action):
    git = ["git", "-C", str(action.checkout)]
    for name, content in action.files.items():
        path = action.checkout / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    run([*git, "add", "--", *action.files])
    author = ["--author", action.author] if action.author else []
    run([*git, "commit", *author, "-m", action.message])
    run([*git, "push", "origin", f"HEAD:{action.branch}"])
