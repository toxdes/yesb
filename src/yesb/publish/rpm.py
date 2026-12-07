"""Publish a signed DNF/RPM repository to object storage."""

import hashlib
import os
import subprocess
from pathlib import PurePosixPath

from yesb.config.model import package_version, release_version
from yesb.helpers.container import prepare_repository
from yesb.helpers.rpm_integrity import RpmEnvelope
from yesb.paths import confined_path
from yesb.plan import Delete, Plan, tree_uploads
from yesb.process import check_tools
from yesb.publish.repository import (
    archived,
    check_redirect,
    marker_upload,
    plan_release,
    release_marker_key,
    PUBLIC_KEYS,
    export_public_keys,
    serve,
    signing_key,
)
from yesb.repo.rpm import RPMMD, metadata_records, primary_packages, relocate, rpm_package_name
from yesb.signing import signer_from_env
from yesb.storage import IMMUTABLE


def upload_order(relative):
    """Publish RPM payloads before the repository entry-point metadata."""
    if relative.suffix == ".rpm" or relative.name in PUBLIC_KEYS:
        return 0
    return {"repomd.xml.asc": 2, "repomd.xml": 3}.get(relative.name, 1)


def upload_headers(relative):
    return {"CacheControl": IMMUTABLE if relative.suffix == ".rpm" else "no-cache"}


def find_rpms(config):
    return config.output_paths(f"rpm.{arch.deb}" for arch in config.build.archs)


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


ARCHIVE = "gh"


def history_locations(context, existing_metadata, existing):
    """Locations of this project's earlier packages that stay installable; see apt.history_stanzas.

    Archiving a stored package moves its location in existing_metadata, so
    createrepo reuses its record without the payload.
    """
    config = context.config
    prefix, mode = config.hosting.rpm.prefix, config.hosting.rpm.history
    if existing_metadata is None:
        return []
    kept = []
    for package in primary_packages(existing_metadata):
        if package["name"] != config.rpm.package_name or package["version"] == package_version(config.project.version):
            continue
        href = package["href"]
        if href.startswith(f"{ARCHIVE}/"):
            if mode == "github":
                kept.append(href)
        elif mode == "direct":
            if f"{prefix}/{href}" in existing:
                kept.append(href)
        elif archived(context, release_version(package["version"]), href, package["sha256"]):
            moved = f"{ARCHIVE}/{config.github.tag_for(release_version(package['version']))}/{PurePosixPath(href).name}"
            relocate(existing_metadata, href, moved)
            kept.append(moved)
    return sorted(kept)


def repo_file(config, signed):
    """The .repo file users add with dnf config-manager addrepo --from-repofile=<url>."""
    url = f"{config.hosting.public_base_url.rstrip('/')}/{config.hosting.rpm.prefix}"
    check = f"gpgcheck=1\nrepo_gpgcheck=1\ngpgkey={url}/pubkey.asc\n" if signed else "gpgcheck=0\n"
    return f"[{config.hosting.origin}]\nname={config.hosting.label}\nbaseurl={url}\nenabled=1\n{check}"


def write_repo_file(config, repo, signed):
    key = f"{config.hosting.rpm.prefix}/{config.hosting.origin}.repo"
    (repo / key).write_text(repo_file(config, signed))
    return key


def sign_repomd(repomd, key_id, passphrase=None):
    command = ["gpg", "--batch", "--yes", "--local-user", key_id]
    options = {}
    if passphrase:
        command += ["--pinentry-mode", "loopback", "--passphrase-fd", "0"]
        options["input"] = passphrase.encode()
    output = repomd.with_name("repomd.xml.asc")
    subprocess.run([*command, "--detach-sign", "--armor", "-o", str(output), str(repomd)], check=True, **options)


def stage(config, repo, existing_package_keys, existing_metadata, history=()):
    """Build the repository in the helper image; return its manifest of keys."""
    if config.rpm is None:
        raise RuntimeError("rpm: add an [rpm] section")
    check_tools("docker")
    repo.mkdir()
    print(f"Building RPM repository in {repo} ...")
    return prepare_repository(
        "rpm",
        config.rpm.helper_image,
        repo,
        find_rpms(config),
        dict(
            prefix=config.hosting.rpm.prefix,
            package_name=config.rpm.package_name,
            existing_package_keys=existing_package_keys,
            history=list(history),
        ),
        existing_metadata=existing_metadata,
        signer=signer_from_env(),
    )


def lock_key(config):
    return f"{config.hosting.rpm.prefix}/.publish.lock"


def plan(context):
    config = context.config
    if config.rpm is None:
        raise RuntimeError("rpm: add an [rpm] section")
    prefix, package_name, version = config.hosting.rpm.prefix, config.rpm.package_name, config.project.version
    result = Plan("rpm")
    packages = {f"{prefix}/{path.name}": path for path in find_rpms(config)}
    marker = release_marker_key(prefix, package_name, version)
    existing = set(context.bucket.list(prefix))
    gpg_key = signing_key(context, result)
    if gpg_key:
        signer = signer_from_env()
        for path in packages.values():
            try:
                RpmEnvelope(path).verify_output(path, signer)
            except RuntimeError:
                result.blockers.append(f"{path.name}: not signed by GPG_KEY_ID; run yesb build with it set")
    history_mode = config.hosting.rpm.history
    if history_mode == "github":
        check_redirect(context, result, f"{prefix}/{ARCHIVE}", next(iter(packages.values())).name)
    for key in sorted(existing):
        if PurePosixPath(key).parent == PurePosixPath(prefix) and key.endswith(".repo"):
            if key != f"{prefix}/{config.hosting.origin}.repo":
                result.blockers.append(
                    f"{key} exists, so this repository's [hosting] origin is {PurePosixPath(key).stem!r}, "
                    f"not {config.hosting.origin!r}; projects sharing a repository must use the same origin"
                )
    name = f"{package_name} {version}"
    if result.blockers or not plan_release(context, result, existing, packages, marker, name):
        return result

    existing_package_keys = sorted(key for key in existing if key.endswith(".rpm"))
    existing_metadata = load_existing_metadata(
        context.bucket, prefix, context.workdir / "existing", existing_package_keys
    )
    history = history_locations(context, existing_metadata, existing) if history_mode else []
    repo = context.workdir / "repo"
    manifest = stage(config, repo, existing_package_keys, existing_metadata, history)
    if gpg_key:
        repomd = confined_path(repo, f"{prefix}/repodata/repomd.xml")
        sign_repomd(repomd, gpg_key, os.environ.get("GPG_PASSPHRASE"))
        signer_from_env().verify(repomd.with_name("repomd.xml.asc"), repomd)
        manifest |= export_public_keys(gpg_key, repo, prefix)
        manifest.add(f"{prefix}/repodata/repomd.xml.asc")
    if config.hosting.public_base_url:
        manifest.add(write_repo_file(config, repo, signed=bool(gpg_key)))

    result.actions += tree_uploads(
        repo,
        manifest,
        existing,
        order=upload_order,
        headers=upload_headers,
        immutable=lambda key: key.suffix == ".rpm",
    )
    if history_mode != "direct":
        old = (key for key in existing_package_keys if rpm_package_name(key) == package_name)
        result.actions += [Delete(key) for key in old if key not in packages]
    result.actions.append(marker_upload(context, marker, name))
    return result


def serve_repository(config, workdir):
    """Serve this release alone for local install tests."""
    if config.hosting.rpm is None:
        raise RuntimeError("hosting.rpm: required for an RPM repository")
    stage(config, workdir / "repo", [], None)
    prefix, package_name = config.hosting.rpm.prefix, config.rpm.package_name
    serve(
        workdir / "repo",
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
