"""Publish a signed DNF/RPM repository to object storage."""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path

from yesb.helpers.container import prepare_repository
from yesb.paths import confined_path
from yesb.process import check_tools
from yesb.publish.repository import (
    Mode,
    reject_published_release,
    release_marker_key,
    require_helper_image,
    serve,
    write_release_marker,
)
from yesb.repo.rpm import RPMMD, metadata_records, rpm_package_name
from yesb.signing import export_public_key, signer_from_env
from yesb.storage import IMMUTABLE, Bucket


def upload_order(relative):
    """Publish RPM payloads before the repository entry-point metadata."""
    if relative.suffix == ".rpm" or relative.name == "pubkey.gpg":
        return 0
    return {"repomd.xml.asc": 2, "repomd.xml": 3}.get(relative.name, 1)


def upload_headers(relative):
    return {"CacheControl": IMMUTABLE if relative.suffix == ".rpm" else "no-cache"}


def find_rpms(config):
    rpms = [config.build.output_dir / config.package_files(arch).rpm for arch in config.build.archs]
    missing = [path.name for path in rpms if not path.is_file()]
    if missing:
        raise RuntimeError(f"missing .rpm file(s): {', '.join(missing)}")
    return rpms


def load_existing_metadata(bucket, prefix, destination, existing_package_keys):
    """Download only the XML indexes referenced by the repository entry point."""
    repomd = destination / "repodata/repomd.xml"
    repomd.parent.mkdir(parents=True, exist_ok=True)
    if not bucket.download_optional(f"{prefix}/repodata/repomd.xml", repomd):
        if existing_package_keys:
            raise RuntimeError("existing RPM payloads have no repository metadata; refusing to drop them")
        return None
    for href, entry in metadata_records(repomd).values():
        path = destination / href
        if not bucket.download_optional(f"{prefix}/{href}", path):
            raise RuntimeError(f"missing existing RPM metadata: {href}")
        checksum = entry.find(f"{{{RPMMD}}}checksum")
        algorithm = checksum.get("type", "") if checksum is not None else ""
        algorithm = "sha1" if algorithm == "sha" else algorithm
        if algorithm not in {"sha1", "sha256", "sha512"}:
            raise RuntimeError(f"unsupported RPM metadata checksum: {algorithm}")
        with path.open("rb") as body:
            if hashlib.file_digest(body, algorithm).hexdigest() != checksum.text:
                raise RuntimeError(f"RPM metadata checksum mismatch: {href}")
    return destination


def sign_repomd(repomd, key_id, passphrase=None):
    command = ["gpg", "--batch", "--yes", "--local-user", key_id]
    options = {}
    if passphrase:
        command += ["--pinentry-mode", "loopback", "--passphrase-fd", "0"]
        options["input"] = passphrase.encode()
    output = repomd.with_name("repomd.xml.asc")
    subprocess.run([*command, "--detach-sign", "--armor", "-o", str(output), str(repomd)], check=True, **options)


def publish(config, mode, *, allow_unsigned=False):
    if config.rpm is None:
        raise RuntimeError("rpm: add an [rpm] section")
    image = require_helper_image(config.rpm.helper_image, "rpm.helper_image")
    prefix = config.hosting.rpm_prefix
    package_name = config.rpm.package_name
    version = config.project.version

    check_tools("docker")
    gpg_key = os.environ.get("GPG_KEY_ID")
    if gpg_key:
        check_tools("gpg")
    signer = signer_from_env()
    if mode is Mode.PUBLISH and not gpg_key and not allow_unsigned:
        raise RuntimeError("GPG_KEY_ID is required to publish; pass --allow-unsigned to override")

    rpms = find_rpms(config)
    print(f"Found {len(rpms)} package(s):")
    for rpm in rpms:
        print(f"  {rpm.name}")

    with ExitStack() as cleanup:
        repo = Path(tempfile.mkdtemp(prefix=f"{package_name}-rpm-"))
        if mode is not Mode.DRY_RUN:
            cleanup.callback(shutil.rmtree, repo, ignore_errors=True)
        bucket = None
        existing_package_keys = []
        existing_metadata = None
        current_package_keys = {f"{prefix}/{rpm.name}" for rpm in rpms}
        if mode is Mode.PUBLISH:
            bucket = Bucket.from_env()
            cleanup.callback(bucket.lock(f"{prefix}/.publish.lock"))
            existing_package_keys = bucket.list(prefix, suffix=".rpm")
            markers = bucket.list(f"{prefix}/.published/{package_name}", suffix=".published")
            reject_published_release(
                [key for key in existing_package_keys if rpm_package_name(key) == package_name] + markers,
                current_package_keys | {release_marker_key(prefix, package_name, version)},
                package_name,
                version,
            )
            print("Reading existing shared RPM metadata ...")
            existing_dir = Path(tempfile.mkdtemp(prefix="yesb-rpm-existing-"))
            cleanup.callback(shutil.rmtree, existing_dir, ignore_errors=True)
            existing_metadata = load_existing_metadata(bucket, prefix, existing_dir, existing_package_keys)
            print(f"Found {len(existing_package_keys)} existing RPM object(s); no payload downloads.")

        print(f"\nBuilding RPM repository in {repo} ...")
        manifest = prepare_repository(
            "rpm",
            image,
            repo,
            rpms,
            dict(prefix=prefix, package_name=package_name, existing_package_keys=existing_package_keys),
            existing_metadata=existing_metadata,
            signer=signer,
        )

        if mode is Mode.SERVE:
            serve(
                repo,
                lambda port: [
                    "docker run --network=host --rm -it fedora:latest bash",
                    "# inside the container:",
                    f"tee /etc/yum.repos.d/{package_name}.repo <<'EOF'",
                    f"[{package_name}]",
                    f"baseurl=http://localhost:{port}/{prefix}",
                    "gpgcheck=0",
                    "enabled=1",
                    "EOF",
                    f"dnf install {package_name}",
                ],
            )
            return

        if gpg_key:
            repomd = confined_path(repo, f"{prefix}/repodata/repomd.xml")
            sign_repomd(repomd, gpg_key, os.environ.get("GPG_PASSPHRASE"))
            signer.verify(repomd.with_name("repomd.xml.asc"), repomd)
            export_public_key(gpg_key, repo / prefix / "pubkey.gpg")
            manifest |= {f"{prefix}/repodata/repomd.xml.asc", f"{prefix}/pubkey.gpg"}
        else:
            print("note: GPG_KEY_ID not set; repository is unsigned", file=sys.stderr)

        if mode is Mode.DRY_RUN:
            print(f"Dry run; nothing uploaded. Repository: {repo}")
            return

        print("Uploading ...")
        bucket.upload_tree(
            repo,
            allowed_keys=manifest,
            order=upload_order,
            headers=upload_headers,
            skip_existing=existing_package_keys,
        )
        stale = sorted(
            key
            for key in existing_package_keys
            if rpm_package_name(key) == package_name and key not in current_package_keys
        )
        if stale:
            print(f"Removing {len(stale)} old {package_name} package(s) ...")
            bucket.delete(stale)
        write_release_marker(bucket, prefix, package_name, version)
    print(f"\nRepository published for {package_name} {version}.")
