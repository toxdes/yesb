"""Publish a signed Alpine repository to object storage.

apk reads <prefix>/<arch>/APKINDEX.tar.gz and <prefix>/<arch>/<name>-<version>.apk,
and trusts the key <prefix>/<origin>.rsa.pub once users copy it to /etc/apk/keys.
"""

import shutil
from pathlib import PurePosixPath

from yesb import apk
from yesb.config.model import apk_version
from yesb.plan import Delete, Plan, tree_uploads
from yesb.publish.repository import marker_uploads, plan_release, release_markers, serve
from yesb.storage import IMMUTABLE

INDEX = "APKINDEX.tar.gz"


def repository(config):
    repository = config.repositories.get("apk")
    if repository is None:
        raise RuntimeError("repositories.apk: required for an Alpine repository")
    return repository


def package_names(config):
    return [package.name for package in config.repository_packages("apk")]


def find_packages(config):
    """Built packages by repository key."""
    prefix = repository(config).prefix
    built = [artifact for artifact in config.built() if artifact.format == "apk"]
    paths = config.output_paths(artifact.id for artifact in built)
    return {f"{prefix}/{artifact.arch.rpm}/{package_file(config, artifact.package)}": path for artifact, path in zip(built, paths)}


def package_file(config, name):
    """The repository file name, which apk expects without the arch."""
    return f"{name}-{apk_version(config.project.version, config.packages[name].apk.release)}.apk"


def upload_order(relative):
    """Packages and the key before the indexes that name them."""
    return 1 if relative.name == INDEX else 0


def upload_headers(relative):
    return {"CacheControl": IMMUTABLE if relative.suffix == ".apk" else "no-cache"}


def stage(config, repo, packages, indexes, signer):
    """Write packages, each arch's index with this release added, and the public key; return the manifest.

    indexes maps each arch directory to the entries to keep from its current index.
    """
    prefix = repository(config).prefix
    manifest = set()
    added = {}
    for key, path in packages.items():
        arch = PurePosixPath(key).parent.name
        destination = repo / key
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, destination)
        added.setdefault(arch, []).append(apk.index_entry(path.read_bytes()))
        manifest.add(key)
    for arch, entries in added.items():
        index = f"{prefix}/{arch}/{INDEX}"
        entries = sorted([*indexes.get(arch, []), *entries], key=index_order)
        (repo / index).write_bytes(apk.write_index(entries, config.bucket.label, signer))
        manifest.add(index)
    if signer:
        key = f"{prefix}/{signer.name}"
        (repo / key).write_bytes(signer.public_key)
        manifest.add(key)
    return manifest


def index_order(entry):
    fields = dict(line.split(":", 1) for line in entry.splitlines())
    return fields["P"], fields["V"]


def lock_key(config):
    return f"{config.repositories['apk'].prefix}/.publish.lock"


def check_key(context, plan, existing, signer):
    """Block unless the repository's key, if any, is this origin's and matches APK_PRIVATE_KEY_FILE."""
    prefix = repository(context.config).prefix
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
    """Entries of the current arch index to keep; collect keys of this project's replaced files in stale."""
    config = context.config
    prefix, history = repository(config).prefix, repository(config).history
    names = package_names(config)
    path = context.workdir / f"{arch}-{INDEX}"
    current = path.read_bytes() if context.bucket.download_optional(f"{prefix}/{arch}/{INDEX}", path) else None
    kept = []
    for text, fields in apk.read_index(current):
        key = f"{prefix}/{arch}/{fields['P']}-{fields['V']}.apk"
        if fields["P"] not in names:
            kept.append(text)
        elif key not in packages:
            if history == "bucket" and key in existing:
                kept.append(text)
            elif key in existing:
                stale.append(key)
    return kept


def plan(context):
    config = context.config
    prefix, names, version = repository(config).prefix, package_names(config), config.project.version
    result = Plan("apk")
    packages = find_packages(config)
    existing = set(context.bucket.list(prefix))
    signer = apk.signer_from_env(config.origin)
    if signer is None:
        result.blockers.append(f"{apk.KEY_ENV} is required; apk refuses unsigned repositories")
        return result
    check_key(context, result, existing, signer)
    check_signatures(result, packages, signer)
    markers = release_markers(prefix, names, version)
    name = f"{' '.join(names)} {version}"
    if result.blockers or not plan_release(context, result, existing, packages, markers, name):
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
    result.actions += marker_uploads(context, markers, name)
    return result


def serve_repository(config, workdir, port=None):
    """Serve this release alone for local install tests."""
    prefix, names = repository(config).prefix, package_names(config)
    signer = apk.signer_from_env(config.origin)
    stage(config, workdir / "repo", find_packages(config), {}, signer)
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
            f"apk add{allow} --repository http://localhost:{port}/{prefix} {' '.join(names)}",
        ],
        port,
    )
