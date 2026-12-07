"""Upload declared release artifacts as direct downloads."""

from yesb.checksum import compute_hashes
from yesb.plan import Change, Plan, Upload
from yesb.storage import IMMUTABLE

CHECKSUM_HEADERS = {"ContentType": "text/plain", "CacheControl": IMMUTABLE}
LATEST_HEADERS = {"ContentType": "text/plain", "CacheControl": "no-cache"}


def artifact_uploads(context, plan, prefix, paths):
    """Plan each file and its .sha256 sidecar below prefix.

    Published files are immutable: an existing file is kept when its
    published checksum matches, and blocks the plan when it differs.
    """
    existing = set(context.bucket.list(prefix))
    sidecars = context.workdir / "checksums"
    sidecars.mkdir(exist_ok=True)
    for path in paths:
        key = f"{prefix}/{path.name}"
        checksum = compute_hashes(path)[2]
        sidecar = sidecars / f"{path.name}.sha256"
        sidecar.write_text(f"{checksum}  {path.name}\n")
        published = context.bucket.read_text_optional(key + ".sha256") if key in existing else None
        if published is not None and published.split()[:1] != [checksum]:
            plan.blockers.append(f"{key}: published checksum differs from {path}")
            continue
        plan.actions.append(Upload(key, path, Change.KEEP if key in existing else Change.ADD))
        plan.actions.append(
            Upload(key + ".sha256", sidecar, Change.KEEP if published else Change.ADD, CHECKSUM_HEADERS)
        )


def latest_upload(context, prefix):
    """Point <prefix>/<project id>.latest at this version, after its files."""
    key = f"{prefix}/{context.config.project.id}.latest"
    version = context.config.project.version
    path = context.workdir / "latest"
    path.write_text(f"{version}\n")
    published = context.bucket.read_text_optional(key)
    if published is None:
        return Upload(key, path, Change.ADD, LATEST_HEADERS, version)
    old = published.strip()
    if old == version:
        return Upload(key, path, Change.KEEP, LATEST_HEADERS)
    return Upload(key, path, Change.CHANGE, LATEST_HEADERS, f"{old} -> {version}")


def lock_key(config):
    return f"{config.hosting.release_prefix}/.direct.lock"


def plan(context):
    config = context.config
    if config.direct is None:
        raise RuntimeError("direct: add a [direct] section")
    result = Plan("direct")
    prefix = config.hosting.release_prefix
    artifact_uploads(context, result, prefix, config.output_paths(config.direct.artifacts))
    result.actions.append(latest_upload(context, prefix))
    return result
