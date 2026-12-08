"""Publish declared artifacts and their SHA256SUMS as one GitHub release."""

import subprocess

from yesb.checksum import digest
from yesb.plan import Change, CreateRelease, Plan, UploadAsset


def lock_key(config):
    return None


def _head(root):
    result = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"github: {root} is not a Git checkout; creating the release tag needs its HEAD commit")
    return result.stdout.strip()


def plan(context):
    """Plan the release, then each asset.

    Published assets are immutable: a matching one is kept, a differing one
    blocks the plan.
    """
    config = context.config
    github = config.github
    if github is None:
        raise RuntimeError("github: add a [github] section")
    paths = config.output_paths(github.artifacts)
    sums = context.workdir / "SHA256SUMS"
    sums.write_text("".join(f"{digest(path)}  {path.name}\n" for path in paths))
    files = [*paths, sums]
    result = Plan("github")
    releases = context.releases
    published = releases.assets(github.tag, {path.name for path in files})
    if published is None:
        commit = None
        if not releases.has_tag(github.tag):
            commit = _head(config.root)
            if not releases.has_commit(commit):
                result.blockers.append(f"{github.tag}: HEAD {commit[:12]} is not pushed to {github.repository}")
        result.actions.append(CreateRelease(github.tag, commit))
        published = {}
    for path in files:
        if path.name not in published:
            result.actions.append(UploadAsset(github.tag, path, Change.ADD))
        elif published[path.name] == digest(path):
            result.actions.append(UploadAsset(github.tag, path, Change.KEEP))
        else:
            source = "this build's checksums" if path == sums else path
            result.blockers.append(f"{github.tag}/{path.name}: published file differs from {source}")
    return result
