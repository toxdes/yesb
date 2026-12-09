"""Publish a signed Alpine repository to object storage.

apk reads <prefix>/<arch>/APKINDEX.tar.gz and <prefix>/<arch>/<name>-<version>.apk,
and trusts the key <prefix>/<origin>.rsa.pub once users copy it to /etc/apk/keys.
"""

import shutil
from pathlib import PurePosixPath

from yesb import apk
from yesb.config.model import apk_version
from yesb.plan import Delete, Plan, tree_uploads
from yesb.publish.repository import marker_upload, plan_release, release_marker_key, serve
from yesb.storage import IMMUTABLE

INDEX = "APKINDEX.tar.gz"


def package_file(config):
    return f"{config.apk.package_name}-{apk_version(config.project.version, config.apk.release)}.apk"


def find_packages(config):
    """Built packages by repository key."""
    prefix, file = config.apk.repository.prefix, package_file(config)
    paths = config.output_paths(f"apk.{arch.deb}" for arch in config.build.archs)
    return {f"{prefix}/{arch.rpm}/{file}": path for arch, path in zip(config.build.archs, paths)}


def upload_order(relative):
    """Packages and the key before the indexes that name them."""
    return 1 if relative.name == INDEX else 0


def upload_headers(relative):
    return {"CacheControl": IMMUTABLE if relative.suffix == ".apk" else "no-cache"}


def stage(config, repo, packages, indexes, signer):
    """Write packages, each arch's index with this release added, and the public key; return the manifest.

    indexes maps each arch directory to the entries to keep from its current index.
    """
    prefix = config.apk.repository.prefix
    manifest = set()
    for key, path in packages.items():
        arch = PurePosixPath(key).parent.name
        destination = repo / key
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, destination)
        entries = sorted([*indexes.get(arch, []), apk.index_entry(path.read_bytes())], key=index_order)
        index = f"{prefix}/{arch}/{INDEX}"
        (repo / index).write_bytes(apk.write_index(entries, config.bucket.label, signer))
        manifest |= {key, index}
    if signer:
        key = f"{prefix}/{signer.name}"
        (repo / key).write_bytes(signer.public_key)
        manifest.add(key)
    return manifest


def index_order(entry):
    fields = dict(line.split(":", 1) for line in entry.splitlines())
    return fields["P"], fields["V"]


def lock_key(config):
    return f"{config.apk.repository.prefix}/.publish.lock"


def check_key(context, plan, existing, signer):
    """Block unless the repository's key, if any, is this origin's and matches APK_PRIVATE_KEY_FILE."""
    prefix = context.config.apk.repository.prefix
    for key in sorted(existing):
        path = PurePosixPath(key)
        if str(path.parent) == prefix and path.name.endswith(".rsa.pub") and path.name != signer.name:
            plan.blockers.append(
                f"{key} exists, so this repository's [bucket] origin is {path.name.removesuffix('.rsa.pub')!r}, "
                f"not {context.config.bucket.origin!r}; projects sharing a repository must use the same origin"
            )
    published = context.bucket.read_text_optional(f"{prefix}/{signer.name}")
    if published is not None and published.encode() != signer.public_key:
        plan.blockers.append(f"{prefix}/{signer.name} is another key than {apk.KEY_ENV}")


def check_signatures(plan, packages, signer):
    for path in packages.values():
        signature = apk.package_signature(path.read_bytes())
        if signature is None or signature[0] != signer.name or not signer.verify(signature[1], signature[2]):
            plan.blockers.append(f"{path.name}: not signed by {apk.KEY_ENV}; run yesb build with it set")


def kept_entries(context, existing, packages, arch, stale):
    """Entries of the current arch index to keep; collect keys of this package's replaced files in stale."""
    config = context.config
    prefix = config.apk.repository.prefix
    path = context.workdir / f"{arch}-{INDEX}"
    current = path.read_bytes() if context.bucket.download_optional(f"{prefix}/{arch}/{INDEX}", path) else None
    kept = []
    for text, fields in apk.read_index(current):
        key = f"{prefix}/{arch}/{fields['P']}-{fields['V']}.apk"
        if fields["P"] != config.apk.package_name:
            kept.append(text)
        elif key not in packages:
            if config.apk.repository.history == "bucket" and key in existing:
                kept.append(text)
            elif key in existing:
                stale.append(key)
    return kept


def plan(context):
    config = context.config
    if config.apk is None:
        raise RuntimeError("apk: add an [apk] section")
    prefix, package_name, version = config.apk.repository.prefix, config.apk.package_name, config.project.version
    result = Plan("apk")
    packages = find_packages(config)
    existing = set(context.bucket.list(prefix))
    signer = apk.signer_from_env(config.origin)
    if signer is None:
        result.blockers.append(f"{apk.KEY_ENV} is required; apk refuses unsigned repositories")
        return result
    check_key(context, result, existing, signer)
    check_signatures(result, packages, signer)
    marker = release_marker_key(prefix, package_name, version)
    name = f"{package_name} {version}"
    if result.blockers or not plan_release(context, result, existing, packages, marker, name):
        return result

    stale = []
    archs = {PurePosixPath(key).parent.name for key in packages}
    indexes = {arch: kept_entries(context, existing, packages, arch, stale) for arch in sorted(archs)}
    repo = context.workdir / "repo"
    manifest = stage(config, repo, packages, indexes, signer)
    result.actions += tree_uploads(
        repo,
        manifest,
        existing,
        order=upload_order,
        headers=upload_headers,
        immutable=lambda key: key.suffix == ".apk",
    )
    result.actions += [Delete(key) for key in sorted(stale)]
    result.actions.append(marker_upload(context, marker, name))
    return result


def serve_repository(config, workdir, port=None):
    """Serve this release alone for local install tests."""
    if not (config.apk and config.apk.repository):
        raise RuntimeError("apk.repository: required for an Alpine repository")
    signer = apk.signer_from_env(config.origin)
    stage(config, workdir / "repo", find_packages(config), {}, signer)
    prefix, package_name = config.apk.repository.prefix, config.apk.package_name
    trust = (
        [f"wget -O /etc/apk/keys/{signer.name} http://localhost:{{port}}/{prefix}/{signer.name}"]
        if signer
        else []
    )
    allow = "" if signer else " --allow-untrusted"
    serve(
        workdir / "repo",
        lambda port: [
            "docker run --network=host --rm -it alpine:latest sh",
            "# inside the container:",
            *(line.format(port=port) for line in trust),
            f"apk add{allow} --repository http://localhost:{port}/{prefix} {package_name}",
        ],
        port,
    )
