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
from yesb.progress import Bar, size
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


def _line(action):
    return f"  {action.change.value} {action.label}"


def _transfer(action, send):
    """Run send(progress) under a live bar, then print the action with the file size."""
    total = Path(action.path).stat().st_size
    bar = Bar(_line(action), total)
    try:
        send(bar)
    finally:
        bar.clear()
    print(f"{_line(action)}  {size(total)}", flush=True)


def apply(plan, context, *, verbose=False):
    """Apply plan, printing each action as it completes; return how many actions changed something."""
    if plan.blockers:
        raise RuntimeError(f"{plan.target}: plan is blocked: {'; '.join(plan.blockers)}")
    deletes = []
    changed = 0

    def flush_deletes():
        context.bucket.delete([action.key for action in deletes])
        for action in deletes:
            print(_line(action), flush=True)
        deletes.clear()

    for action in plan.actions:
        if action.change is Change.KEEP:
            if verbose:
                print(_line(action))
            continue
        changed += 1
        if not isinstance(action, Delete) and deletes:
            flush_deletes()
        match action:
            case Upload():
                _transfer(action, lambda bar: context.bucket.upload_file(action.path, action.key, action.headers, bar))
            case Delete():
                deletes.append(action)
            case UploadAsset():
                _transfer(action, lambda bar: context.releases.upload_asset(action.tag, action.path, bar))
            case GitPush():
                print(_line(action), flush=True)
                _push(action)
            case Command():
                print(_line(action), flush=True)
                run(list(action.argv))
            case CreateRelease():
                context.releases.create_release(action.tag, action.commit)
                print(_line(action), flush=True)
            case _:
                raise TypeError(f"unknown plan action: {action!r}")
    if deletes:
        flush_deletes()
    return changed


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
