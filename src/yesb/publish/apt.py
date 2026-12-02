"""Publish a signed APT repository to object storage."""

import gzip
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
from yesb.signing import export_public_key, signer_from_env
from yesb.storage import IMMUTABLE, Bucket


def upload_order(relative):
    """Publish payloads first and client entry-point metadata last."""
    name = relative.name
    if "pool" in relative.parts or name == "pubkey.gpg":
        return 0
    return {"Release": 2, "Release.gpg": 3, "InRelease": 4}.get(name, 1)


def upload_headers(relative):
    return {"CacheControl": IMMUTABLE if "pool" in relative.parts else "no-cache"}


def find_debs(config):
    debs = [config.build.output_dir / config.package_files(arch).deb for arch in config.build.archs]
    missing = [path.name for path in debs if not path.is_file()]
    if missing:
        raise RuntimeError(f"missing .deb file(s): {', '.join(missing)}")
    return debs


def load_existing_packages(bucket, prefix, suite, component, archs, destination):
    """Fetch shared indexes without downloading any package payloads."""
    indexes = {}
    for arch in archs:
        key = f"{prefix}/dists/{suite}/{component}/binary-{arch}/Packages"
        plain = destination / f"Packages-{arch}"
        compressed = destination / f"Packages-{arch}.gz"
        if bucket.download_optional(key, plain):
            indexes[arch] = plain.read_text()
        elif bucket.download_optional(key + ".gz", compressed):
            with gzip.open(compressed, "rt") as file:
                indexes[arch] = file.read()
    return indexes


def sign_release(release_path, key_id, passphrase=None):
    command = ["gpg", "--batch", "--yes", "--local-user", key_id]
    options = {}
    if passphrase:
        command += ["--pinentry-mode", "loopback", "--passphrase-fd", "0"]
        options["input"] = passphrase.encode()
    directory = release_path.parent
    subprocess.run(
        [*command, "--clearsign", "--armor", "-o", str(directory / "InRelease"), str(release_path)],
        check=True,
        **options,
    )
    subprocess.run(
        [*command, "--detach-sign", "--armor", "-o", str(directory / "Release.gpg"), str(release_path)],
        check=True,
        **options,
    )


def publish(config, mode, *, allow_unsigned=False):
    if config.deb is None:
        raise RuntimeError("apt: add a [deb] section")
    image = require_helper_image(config.deb.helper_image, "deb.helper_image")
    hosting = config.hosting
    prefix, suite, component = hosting.apt_prefix, hosting.apt.suite, hosting.apt.component
    package_name = config.deb.package_name
    version = config.project.version
    archs = tuple(arch.deb for arch in config.build.archs)
    pool = f"pool/{component}/{package_name[0]}/{package_name}"

    check_tools("docker")
    gpg_key = os.environ.get("GPG_KEY_ID")
    if gpg_key:
        check_tools("gpg")
    signer = signer_from_env()
    if mode is Mode.PUBLISH and not gpg_key and not allow_unsigned:
        raise RuntimeError("GPG_KEY_ID is required to publish; pass --allow-unsigned to override")

    debs = find_debs(config)
    print(f"Found {len(debs)} package(s):")
    for deb in debs:
        print(f"  {deb.name}")

    with ExitStack() as cleanup:
        repo = Path(tempfile.mkdtemp(prefix=f"{package_name}-apt-"))
        if mode is not Mode.DRY_RUN:
            cleanup.callback(shutil.rmtree, repo, ignore_errors=True)
        bucket = None
        existing = {}
        existing_package_keys = []
        current_package_keys = {f"{prefix}/{pool}/{deb.name}" for deb in debs}
        if mode is Mode.PUBLISH:
            bucket = Bucket.from_env()
            cleanup.callback(bucket.lock(f"{prefix}/.publish.lock"))
            existing_package_keys = bucket.list(f"{prefix}/{pool}", suffix=".deb")
            markers = bucket.list(f"{prefix}/.published/{package_name}", suffix=".published")
            reject_published_release(
                existing_package_keys + markers,
                current_package_keys | {release_marker_key(prefix, package_name, version)},
                package_name,
                version,
            )
            print("Reading existing shared package indexes ...")
            existing_dir = Path(tempfile.mkdtemp(prefix=f"{package_name}-apt-existing-"))
            cleanup.callback(shutil.rmtree, existing_dir, ignore_errors=True)
            existing = load_existing_packages(bucket, prefix, suite, component, archs, existing_dir)

        print(f"\nBuilding apt repository in {repo} ...")
        manifest = prepare_repository(
            "apt",
            image,
            repo,
            debs,
            dict(
                prefix=prefix,
                component=component,
                suite=suite,
                archs=archs,
                package_name=package_name,
                origin=hosting.apt.origin,
                label=hosting.apt.label,
                existing_packages=existing,
            ),
        )

        if mode is Mode.SERVE:
            serve(
                repo,
                lambda port: [
                    "docker run --network=host --rm -it debian:bookworm bash",
                    "# inside the container:",
                    f"echo 'deb [trusted=yes] http://localhost:{port}/{prefix} {suite} {component}' \\",
                    f"  > /etc/apt/sources.list.d/{package_name}.list",
                    f"apt update && apt install {package_name}",
                ],
            )
            return

        if gpg_key:
            release = confined_path(repo, f"{prefix}/dists/{suite}/Release")
            sign_release(release, gpg_key, os.environ.get("GPG_PASSPHRASE"))
            signer.verify(release.with_name("Release.gpg"), release)
            export_public_key(gpg_key, repo / prefix / "pubkey.gpg")
            manifest |= {
                f"{prefix}/dists/{suite}/Release.gpg",
                f"{prefix}/dists/{suite}/InRelease",
                f"{prefix}/pubkey.gpg",
            }
        else:
            print("note: GPG_KEY_ID not set; repository is unsigned", file=sys.stderr)

        if mode is Mode.DRY_RUN:
            print(f"Dry run; nothing uploaded. Repository: {repo}")
            return

        print("Uploading ...")
        bucket.upload_tree(repo, allowed_keys=manifest, order=upload_order, headers=upload_headers)
        stale = sorted(set(existing_package_keys) - current_package_keys)
        if stale:
            print(f"Removing {len(stale)} old {package_name} package(s) ...")
            bucket.delete(stale)
        write_release_marker(bucket, prefix, package_name, version)
    print(f"\nRepository published for {package_name} {version} ({suite}).")
