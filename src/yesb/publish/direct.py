"""Upload declared release artifacts as direct downloads."""

from yesb.checksum import compute_hashes
from yesb.plan import Change, Plan, Upload
from yesb.storage import IMMUTABLE

CHECKSUM_HEADERS = {"ContentType": "text/plain", "CacheControl": IMMUTABLE}


def find_artifacts(config):
    """Return each declared artifact's path, failing when any is missing."""
    paths = [config.build.output_dir / artifact.name for artifact in config.artifacts]
    missing = [path.name for path in paths if not path.is_file()]
    if missing:
        raise RuntimeError(f"missing release artifact(s): {', '.join(missing)}")
    return paths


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


def lock_key(config):
    return f"{config.hosting.release_prefix}/.direct.lock"


def plan(context):
    config = context.config
    if not config.artifacts:
        raise RuntimeError("direct: declare [[release.artifacts]]")
    result = Plan("direct")
    artifact_uploads(context, result, config.hosting.release_prefix, find_artifacts(config))
    return result
