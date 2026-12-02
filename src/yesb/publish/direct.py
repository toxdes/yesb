"""Upload declared release artifacts as direct downloads."""

from contextlib import ExitStack

from yesb.checksum import compute_hashes
from yesb.storage import Bucket


def find_artifacts(config):
    """Return (artifact, path) pairs, failing when any declared file is missing."""
    paths = [(artifact, config.build.output_dir / artifact.name) for artifact in config.artifacts]
    missing = [artifact.name for artifact, path in paths if not path.is_file()]
    if missing:
        raise RuntimeError(f"missing release artifact(s): {', '.join(missing)}")
    return paths


def upload_artifacts(bucket, prefix, artifacts):
    """Upload each artifact and its .sha256, skipping objects that exist."""
    existing = set(bucket.list(prefix))
    for artifact, path in artifacts:
        key = f"{prefix}/{artifact.name}"
        if key in existing:
            print(f"  {key} (unchanged)")
        else:
            bucket.upload_file(path, key)
        checksum_key = key + ".sha256"
        if checksum_key in existing:
            print(f"  {checksum_key} (unchanged)")
        else:
            bucket.upload_text(f"{compute_hashes(path)[2]}  {artifact.name}\n", checksum_key)


def publish(config):
    if not config.artifacts:
        raise RuntimeError("direct: declare [[release.artifacts]]")
    artifacts = find_artifacts(config)
    prefix = config.hosting.release_prefix
    bucket = Bucket.from_env()
    with ExitStack() as cleanup:
        cleanup.callback(bucket.lock(f"{prefix}/.direct.lock"))
        print(f"Uploading {len(artifacts)} release artifact(s) ...")
        upload_artifacts(bucket, prefix, artifacts)
    print("Done.")
