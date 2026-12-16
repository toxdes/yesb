"""Publish a signed APT repository to object storage."""

import gzip
import os
import subprocess
from pathlib import PurePosixPath

from yesb.config.model import package_version, release_version
from yesb.helpers.container import prepare_repository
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
from yesb.repo.apt import parse_packages, pool_path, stanza_fields
from yesb.signing import signer_from_env
from yesb.storage import IMMUTABLE


def upload_order(relative):
    """Publish payloads first and client entry-point metadata last."""
    name = relative.name
    if "pool" in relative.parts or name in PUBLIC_KEYS:
        return 0
    return {"Release": 2, "Release.gpg": 3, "InRelease": 4}.get(name, 1)


def upload_headers(relative):
    return {"CacheControl": IMMUTABLE if "pool" in relative.parts else "no-cache"}


def find_debs(config):
    """Every package's built debs, mapped to their package name."""
    debs = [artifact for artifact in config.built() if artifact.format == "deb"]
    return dict(zip(config.output_paths(artifact.id for artifact in debs), (artifact.package for artifact in debs)))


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


def sign_repository(repo, layout, key_id):
    """Sign Release as InRelease and Release.gpg and add the public keys; return the keys of the files added."""
    release = confined_path(repo, f"{layout.prefix}/dists/{layout.suite}/Release")
    sign_release(release, key_id, os.environ.get("GPG_PASSPHRASE"))
    signer_from_env().verify(release.with_name("Release.gpg"), release)
    dists = f"{layout.prefix}/dists/{layout.suite}"
    return export_public_keys(key_id, repo, layout.prefix) | {f"{dists}/Release.gpg", f"{dists}/InRelease"}


class Layout:
    """Where this project's packages live in the shared repository."""

    def __init__(self, config):
        apt = config.repositories.get("apt")
        if apt is None:
            raise RuntimeError("repositories.apt: required for an APT repository")
        self.prefix, self.suite, self.component = apt.prefix, apt.suite, apt.component
        self.package_names = [package.name for package in config.repository_packages("apt")]
        self.version = config.project.version
        self.archs = tuple(arch.deb for arch in config.build.archs)

    def pool(self, name):
        return f"{self.prefix}/{pool_path(self.component, name)}"


ARCHIVE = "pool/gh"


def history_stanzas(context, layout, index, existing):
    """This project's earlier entries that stay installable, as index text.

    bucket keeps entries whose package is still stored. github keeps archived
    entries and archives each stored one whose GitHub release holds the same
    file; the rest are dropped.
    """
    mode = context.config.repositories["apt"].history
    kept = []
    for (package, _, version), stanza in parse_packages(index).items():
        if package not in layout.package_names or version == package_version(layout.version):
            continue
        filename = stanza_fields(stanza)["Filename"]
        if filename.startswith(f"{ARCHIVE}/"):
            if mode == "github":
                kept.append(stanza)
        elif mode == "bucket":
            if f"{layout.prefix}/{filename}" in existing:
                kept.append(stanza)
        else:
            name = PurePosixPath(filename).name
            if archived(context, version, name, stanza_fields(stanza)["SHA256"]):
                moved = archive_path(context.config, ARCHIVE, release_version(version), name)
                kept.append(stanza.replace(f"Filename: {filename}", f"Filename: {moved}"))
    return "\n\n".join(kept)


def repository_options(config, existing_packages, history=None):
    """What the helper needs to write the repository; Release fields come from here."""
    layout = Layout(config)
    return dict(
        prefix=layout.prefix,
        component=layout.component,
        suite=layout.suite,
        archs=layout.archs,
        package_names=layout.package_names,
        origin=config.bucket.origin,
        label=config.bucket.label,
        existing_packages=existing_packages,
        history=history or {},
    )


def stage(config, repo, existing_packages, history=None):
    """Build the repository in the helper image; return its manifest of keys."""
    check_tools("docker")
    repo.mkdir()
    options = repository_options(config, existing_packages, history)
    return prepare_repository("apt", config.helper_images.apt, repo, list(find_debs(config)), options)


def lock_key(config):
    return f"{config.repositories['apt'].prefix}/.publish.lock"


def plan(context):
    config = context.config
    layout = Layout(config)
    result = Plan("apt")
    debs = find_debs(config)
    packages = {f"{layout.pool(name)}/{deb.name}": deb for deb, name in debs.items()}
    markers = release_markers(layout.prefix, layout.package_names, layout.version)
    existing = set(context.bucket.list(layout.prefix))
    gpg_key = signing_key(context, result)
    history_mode = config.repositories["apt"].history
    if history_mode == "github":
        check_redirect(context, result, f"{layout.prefix}/{ARCHIVE}", next(iter(debs)).name)
    published = context.bucket.read_text_optional(f"{layout.prefix}/dists/{layout.suite}/Release")
    if published is not None:
        fields = dict(line.split(": ", 1) for line in published.splitlines() if ": " in line)
        identity = {"Origin": config.bucket.origin, "Label": config.bucket.label}
        for field, value in identity.items():
            if fields.get(field, value) != value:
                result.blockers.append(
                    f"{layout.prefix}: published {field} is {fields[field]!r}, not {value!r}; "
                    "projects sharing a repository must use the same [bucket] origin and label, "
                    "and changing them makes apt update fail for existing users"
                )
    name = f"{' '.join(layout.package_names)} {layout.version}"
    if result.blockers or not plan_release(context, result, existing, packages, markers, name):
        return result

    indexes = context.workdir / "existing"
    indexes.mkdir()
    existing_packages = load_existing_packages(
        context.bucket, layout.prefix, layout.suite, layout.component, layout.archs, indexes
    )
    history = {}
    if history_mode:
        history = {arch: history_stanzas(context, layout, index, existing) for arch, index in existing_packages.items()}
    repo = context.workdir / "repo"
    manifest = set(stage(config, repo, existing_packages, history))
    if gpg_key:
        manifest |= sign_repository(repo, layout, gpg_key)

    result.actions += tree_uploads(
        repo,
        manifest,
        existing,
        order=upload_order,
        headers=upload_headers,
        immutable=lambda key: "pool" in key.parts,
    )
    if history_mode != "bucket":
        pools = tuple(f"{layout.pool(name)}/" for name in layout.package_names)
        old = sorted(key for key in existing if key.startswith(pools) and key.endswith(".deb"))
        result.actions += [Delete(key) for key in old if key not in packages]
    result.actions += marker_uploads(context, markers, name)
    return result


def serve_repository(config, workdir, port=None):
    """Serve this release alone for local install tests, signed when GPG_KEY_ID is set."""
    layout, repo = Layout(config), workdir / "repo"
    key_id = os.environ.get("GPG_KEY_ID")
    stage(config, repo, {})
    run, trust = "docker run --network=host --rm -it", "trusted=yes"
    if key_id:
        sign_repository(repo, layout, key_id)
        # debian images have no curl or wget, so the key is mounted.
        keyring = f"/etc/apt/keyrings/{config.origin}.asc"
        run += f" -v {repo / layout.prefix / 'pubkey.asc'}:{keyring}:ro"
        trust = f"signed-by={keyring}"
    serve(
        repo,
        lambda port: [
            f"{run} debian:stable bash",
            "# inside the container:",
            f"echo 'deb [{trust}] http://{HOST}:{port}/{layout.prefix} {layout.suite} {layout.component}' \\",
            f"  > /etc/apt/sources.list.d/{config.origin}.list",
            f"apt update && apt install {' '.join(layout.package_names)}",
        ],
        port,
    )
