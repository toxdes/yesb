"""Publish a signed DNF/RPM repository to object storage."""

import hashlib
import os
import subprocess
import xml.etree.ElementTree as ET
from pathlib import PurePosixPath

from yesb.config.model import package_version, release_version
from yesb.helpers.container import prepare_repository
from yesb.helpers.rpm_integrity import RpmEnvelope
from yesb.paths import confined_path
from yesb.plan import Delete, Plan, tree_uploads
from yesb.process import check_tools
from yesb.publish.repository import (
    HOST,
    archive_path,
    archived,
    check_redirect,
    marker_uploads,
    plan_release,
    release_markers,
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
    return config.output_paths(artifact.id for artifact in config.built() if artifact.format == "rpm")


def package_names(config):
    return [package.name for package in config.repository_packages("rpm")]


def repository(config):
    repository = config.repositories.get("rpm")
    if repository is None:
        raise RuntimeError("repositories.rpm: required for an RPM repository")
    return repository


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


def stale_metadata(prefix, existing, manifest, previous_repomd):
    """repodata/ keys that neither the new repomd.xml nor the previous one names.

    The previous set stays for a dnf that read the old repomd.xml before this publish.
    """
    keep = set(manifest)
    if previous_repomd is not None:
        locations = ET.parse(previous_repomd).getroot().iter(f"{{{RPMMD}}}location")
        keep |= {f"{prefix}/{location.get('href')}" for location in locations}
    return sorted(key for key in existing if key.startswith(f"{prefix}/repodata/") and key not in keep)


ARCHIVE = "gh"


def history_locations(context, existing_metadata, existing, records):
    """Keep other projects' archives regardless of this project's history policy.

    Archiving a stored package moves its location in existing_metadata, so
    createrepo reuses its record without the payload.
    """
    config = context.config
    prefix, mode = config.repositories["rpm"].prefix, config.repositories["rpm"].history
    names = package_names(config)
    kept = []
    for package in records:
        href = package["href"]
        if package["name"] not in names:
            # Bucket files already reach the helper through existing_package_keys.
            if href.startswith(f"{ARCHIVE}/") and f"{prefix}/{href}" not in existing:
                kept.append(href)
            continue
        if not mode or package["version"] == package_version(config.project.version):
            continue
        if href.startswith(f"{ARCHIVE}/"):
            if mode == "github":
                kept.append(href)
        elif mode == "bucket":
            if f"{prefix}/{href}" in existing:
                kept.append(href)
        elif archived(context, release_version(package["version"]), href, package["sha256"]):
            moved = archive_path(config, ARCHIVE, release_version(package["version"]), PurePosixPath(href).name)
            relocate(existing_metadata, href, moved)
            kept.append(moved)
    return sorted(kept)


def check_shared_packages(records, names, staged):
    """Compare against the previous index independently of the helper's input list."""
    shared = [record for record in records if record["name"] not in names]
    if not shared:
        return
    current = {record["href"]: record for record in primary_packages(staged)}
    for record in shared:
        href = record["href"]
        if not record["sha256"] or current.get(href) != record:
            raise RuntimeError(f"RPM index would lose or change another project's package: {href}")


def repo_file(config, signed):
    """The .repo file users add with dnf config-manager addrepo --from-repofile=<url>."""
    url = f"{config.bucket.url.rstrip('/')}/{config.repositories['rpm'].prefix}"
    check = f"gpgcheck=1\nrepo_gpgcheck=1\ngpgkey={url}/pubkey.asc\n" if signed else "gpgcheck=0\n"
    return f"[{config.bucket.origin}]\nname={config.bucket.label}\nbaseurl={url}\nenabled=1\n{check}"


def write_repo_file(config, repo, signed):
    key = f"{config.repositories['rpm'].prefix}/{config.bucket.origin}.repo"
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


def unsigned_rpms(paths):
    """A message for each RPM that GPG_KEY_ID did not sign."""
    signer, unsigned = signer_from_env(), []
    for path in paths:
        try:
            RpmEnvelope(path).verify_output(path, signer)
        except RuntimeError:
            unsigned.append(f"{path.name}: not signed by GPG_KEY_ID; run yesb build with it set")
    return unsigned


def sign_repository(repo, prefix, key_id):
    """Sign repomd.xml and add the public keys; return the keys of the files added."""
    repomd = confined_path(repo, f"{prefix}/repodata/repomd.xml")
    sign_repomd(repomd, key_id, os.environ.get("GPG_PASSPHRASE"))
    signer_from_env().verify(repomd.with_name("repomd.xml.asc"), repomd)
    return export_public_keys(key_id, repo, prefix) | {f"{prefix}/repodata/repomd.xml.asc"}


def stage(config, repo, existing_package_keys, existing_metadata, history=()):
    """Build the repository in the helper image; return its manifest of keys."""
    check_tools("docker")
    repo.mkdir()
    return prepare_repository(
        "rpm",
        config.helper_images.rpm,
        repo,
        find_rpms(config),
        dict(
            prefix=repository(config).prefix,
            package_names=package_names(config),
            existing_package_keys=existing_package_keys,
            history=list(history),
        ),
        existing_metadata=existing_metadata,
        signer=signer_from_env(),
    )


def lock_key(config):
    return f"{config.repositories['rpm'].prefix}/.publish.lock"


def plan(context):
    config = context.config
    prefix, names, version = repository(config).prefix, package_names(config), config.project.version
    result = Plan("rpm")
    packages = {f"{prefix}/{path.name}": path for path in find_rpms(config)}
    markers = release_markers(prefix, names, version)
    existing = set(context.bucket.list(prefix))
    gpg_key = signing_key(context, result)
    if gpg_key:
        result.blockers += unsigned_rpms(packages.values())
    history_mode = config.repositories["rpm"].history
    if history_mode == "github":
        check_redirect(context, result, f"{prefix}/{ARCHIVE}", next(iter(packages.values())).name)
    for key in sorted(existing):
        if PurePosixPath(key).parent == PurePosixPath(prefix) and key.endswith(".repo"):
            if key != f"{prefix}/{config.bucket.origin}.repo":
                result.blockers.append(
                    f"{key} exists, so this repository's [bucket] origin is {PurePosixPath(key).stem!r}, "
                    f"not {config.bucket.origin!r}; projects sharing a repository must use the same origin"
                )
    name = f"{' '.join(names)} {version}"
    if result.blockers or not plan_release(context, result, existing, packages, markers, name):
        return result

    existing_package_keys = sorted(key for key in existing if key.endswith(".rpm"))
    existing_metadata = load_existing_metadata(
        context.bucket, prefix, context.workdir / "existing", existing_package_keys
    )
    records = primary_packages(existing_metadata) if existing_metadata else []
    history = history_locations(context, existing_metadata, existing, records)
    repo = context.workdir / "repo"
    manifest = set(stage(config, repo, existing_package_keys, existing_metadata, history))
    check_shared_packages(records, names, repo / prefix)
    if gpg_key:
        manifest |= sign_repository(repo, prefix, gpg_key)
    if config.bucket.url:
        manifest.add(write_repo_file(config, repo, signed=bool(gpg_key)))

    result.actions += tree_uploads(
        repo,
        manifest,
        existing,
        order=upload_order,
        headers=upload_headers,
        immutable=lambda key: key.suffix == ".rpm",
    )
    if history_mode != "bucket":
        old = (key for key in existing_package_keys if rpm_package_name(key) in names)
        result.actions += [Delete(key) for key in old if key not in packages]
    previous_repomd = existing_metadata and existing_metadata / "repodata/repomd.xml"
    result.actions += [Delete(key) for key in stale_metadata(prefix, existing, manifest, previous_repomd)]
    result.actions += marker_uploads(context, markers, name)
    return result


def serve_repository(config, workdir, port=None):
    """Serve this release alone for local install tests, signed when GPG_KEY_ID is set."""
    prefix, names = repository(config).prefix, package_names(config)
    key_id = os.environ.get("GPG_KEY_ID")
    if key_id:
        unsigned = unsigned_rpms(find_rpms(config))
        if unsigned:
            raise RuntimeError("; ".join(unsigned))
    stage(config, workdir / "repo", [], None)
    if key_id:
        sign_repository(workdir / "repo", prefix, key_id)

    def repo_lines(port):
        url = f"http://{HOST}:{port}/{prefix}"
        check = ["gpgcheck=1", "repo_gpgcheck=1", f"gpgkey={url}/pubkey.asc"] if key_id else ["gpgcheck=0"]
        return [f"[{config.origin}]", f"baseurl={url}", *check, "enabled=1"]

    serve(
        workdir / "repo",
        lambda port: [
            "docker run --network=host --rm -it fedora:latest bash",
            "# inside the container:",
            # printf, not a heredoc: the printed lines are indented, so an EOF line would not end it.
            "printf '%s\\n' "
            + " ".join(f"'{line}'" for line in repo_lines(port))
            + f" > /etc/yum.repos.d/{config.origin}.repo",
            f"dnf install {' '.join(names)}",
        ],
        port,
    )
