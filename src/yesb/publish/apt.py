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
from yesb.repo.apt import parse_packages, stanza_fields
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
    return config.output_paths(f"deb.{arch.deb}" for arch in config.build.archs)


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


class Layout:
    """Where this project's packages live in the shared repository."""

    def __init__(self, config):
        apt = config.hosting.apt
        if apt is None:
            raise RuntimeError("hosting.apt: required for an APT repository")
        self.prefix, self.suite, self.component = apt.prefix, apt.suite, apt.component
        self.package_name = config.deb.package_name
        self.version = config.project.version
        self.archs = tuple(arch.deb for arch in config.build.archs)
        self.pool = f"{self.prefix}/pool/{self.component}/{self.package_name[0]}/{self.package_name}"


ARCHIVE = "pool/gh"


def history_stanzas(context, layout, index, existing):
    """This project's earlier entries that stay installable, as index text.

    direct keeps entries whose package is still stored. github keeps archived
    entries and archives each stored one whose GitHub release holds the same
    file; the rest are dropped.
    """
    mode = context.config.hosting.apt.history
    kept = []
    for (package, _, version), stanza in parse_packages(index).items():
        if package != layout.package_name or version == package_version(layout.version):
            continue
        filename = stanza_fields(stanza)["Filename"]
        if filename.startswith(f"{ARCHIVE}/"):
            if mode == "github":
                kept.append(stanza)
        elif mode == "direct":
            if f"{layout.prefix}/{filename}" in existing:
                kept.append(stanza)
        else:
            name = PurePosixPath(filename).name
            if archived(context, version, name, stanza_fields(stanza)["SHA256"]):
                tag = context.config.github.tag_for(release_version(version))
                kept.append(stanza.replace(f"Filename: {filename}", f"Filename: {ARCHIVE}/{tag}/{name}"))
    return "\n\n".join(kept)


def repository_options(config, existing_packages, history=None):
    """What the helper needs to write the repository; Release fields come from here."""
    layout = Layout(config)
    return dict(
        prefix=layout.prefix,
        component=layout.component,
        suite=layout.suite,
        archs=layout.archs,
        package_name=layout.package_name,
        origin=config.hosting.origin,
        label=config.hosting.label,
        existing_packages=existing_packages,
        history=history or {},
    )


def stage(config, repo, existing_packages, history=None):
    """Build the repository in the helper image; return its manifest of keys."""
    check_tools("docker")
    repo.mkdir()
    print(f"Building apt repository in {repo} ...")
    options = repository_options(config, existing_packages, history)
    return prepare_repository("apt", config.deb.helper_image, repo, find_debs(config), options)


def lock_key(config):
    return f"{config.hosting.apt.prefix}/.publish.lock"


def plan(context):
    config = context.config
    layout = Layout(config)
    result = Plan("apt")
    debs = find_debs(config)
    packages = {f"{layout.pool}/{deb.name}": deb for deb in debs}
    marker = release_marker_key(layout.prefix, layout.package_name, layout.version)
    existing = set(context.bucket.list(layout.prefix))
    gpg_key = signing_key(context, result)
    history_mode = config.hosting.apt.history
    if history_mode == "github":
        check_redirect(context, result, f"{layout.prefix}/{ARCHIVE}", debs[0].name)
    published = context.bucket.read_text_optional(f"{layout.prefix}/dists/{layout.suite}/Release")
    if published is not None:
        fields = dict(line.split(": ", 1) for line in published.splitlines() if ": " in line)
        identity = {"Origin": config.hosting.origin, "Label": config.hosting.label}
        for field, value in identity.items():
            if fields.get(field, value) != value:
                result.blockers.append(
                    f"{layout.prefix}: published {field} is {fields[field]!r}, not {value!r}; "
                    "projects sharing a repository must use the same [hosting] origin and label, "
                    "and changing them makes apt update fail for existing users"
                )
    name = f"{layout.package_name} {layout.version}"
    if result.blockers or not plan_release(context, result, existing, packages, marker, name):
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
    manifest = stage(config, repo, existing_packages, history)
    if gpg_key:
        release = confined_path(repo, f"{layout.prefix}/dists/{layout.suite}/Release")
        sign_release(release, gpg_key, os.environ.get("GPG_PASSPHRASE"))
        signer_from_env().verify(release.with_name("Release.gpg"), release)
        manifest |= export_public_keys(gpg_key, repo, layout.prefix)
        manifest |= {
            f"{layout.prefix}/dists/{layout.suite}/Release.gpg",
            f"{layout.prefix}/dists/{layout.suite}/InRelease",
        }

    result.actions += tree_uploads(
        repo,
        manifest,
        existing,
        order=upload_order,
        headers=upload_headers,
        immutable=lambda key: "pool" in key.parts,
    )
    if history_mode != "direct":
        old = sorted(key for key in existing if key.startswith(f"{layout.pool}/") and key.endswith(".deb"))
        result.actions += [Delete(key) for key in old if key not in packages]
    result.actions.append(marker_upload(context, marker, name))
    return result


def serve_repository(config, workdir):
    """Serve this release alone, unsigned, for local install tests."""
    layout = Layout(config)
    stage(config, workdir / "repo", {})
    serve(
        workdir / "repo",
        lambda port: [
            "docker run --network=host --rm -it debian:bookworm bash",
            "# inside the container:",
            f"echo 'deb [trusted=yes] http://localhost:{port}/{layout.prefix} {layout.suite} {layout.component}' \\",
            f"  > /etc/apt/sources.list.d/{layout.package_name}.list",
            f"apt update && apt install {layout.package_name}",
        ],
    )
