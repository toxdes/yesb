#!/usr/bin/env python3
"""Build local, unsigned APT and RPM index previews from reviewed GitHub packages."""

import argparse
import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path

from yesb.config import load_config
from yesb.helpers.container import prepare_repository
from yesb.publish import apt, rpm
from yesb.publish.repository import archive_path
from yesb.repo.apt import parse_packages, stanza_fields
from yesb.repo.rpm import primary_packages, relocate
from yesb.signing import GpgSigner


class PublicRepository:
    def __init__(self, base):
        self.base = base.rstrip("/")

    def download_optional(self, key, path):
        subprocess.run(["curl", "-qfsS", "--proto", "=https", "--max-time", "60",
                        "-o", path, f"{self.base}/{key}"], check=True)
        return True


def checked_files(config, directory, digests, versions):
    files = {}
    if any(not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", v) for v in versions):
        raise ValueError("only stable versions are supported")
    if max(versions, key=lambda v: tuple(map(int, v.split(".")))) != config.project.version:
        raise ValueError("the configured version must be the newest selected release")
    for version in versions:
        tag = config.github.tag_for(version)
        if not re.fullmatch(r"[\w.-]+", tag):
            raise ValueError("unsafe release tag")
        endpoint = f"repos/{config.github.repository}/releases/tags/{tag}"
        release = json.loads(subprocess.check_output(["gh", "api", "--hostname", "github.com", endpoint]))
        if release["tag_name"] != tag or release["draft"] or release["prerelease"]:
            raise ValueError(f"expected stable release {tag}")
        published = {a["name"]: a["digest"] for a in release["assets"] if a["state"] == "uploaded"}
        for arch in config.build.archs:
            for target in ("apt", "rpm"):
                for package in config.repository_packages(target):
                    name = package.name
                    filename = (f"{name}_{version}_{arch.deb}.deb" if target == "apt"
                                else f"{name}-{version}-1.{arch.rpm}.rpm")
                    path = directory / filename
                    if path.is_symlink() or not path.is_file():
                        raise ValueError(f"missing regular package {filename}")
                    with path.open("rb") as stream:
                        digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    if digests.get(filename) != digest or published.get(filename) != "sha256:" + digest:
                        raise ValueError(f"digest mismatch: {filename}")
                    files[filename] = (path, version, name, arch.deb, digest)
    if set(files) != set(digests):
        raise ValueError("reviewed manifest must exactly match selected packages")
    return files


def history_stanza(stanza, config, files):
    fields = stanza_fields(stanza)
    name = Path(fields["Filename"]).name
    _, version, package, arch, digest = files[name]
    if (fields["Package"], fields["Version"], fields["Architecture"], fields["SHA256"]) != (
        package, version, arch, digest
    ):
        raise ValueError(f"unexpected DEB metadata: {name}")
    href = archive_path(config, apt.ARCHIVE, version, name)
    return "\n".join(f"Filename: {href}" if line.startswith("Filename: ") else line
                     for line in stanza.splitlines())


def build_apt(config, files, public, tmp, output):
    layout = apt.Layout(config)
    debs = [p for p, *_ in files.values() if p.suffix == ".deb"]
    current = [p for p in debs if files[p.name][1] == layout.version]
    prepare_repository("apt", config.helper_images.apt, tmp / "debs", debs, apt.repository_options(config, {}))
    existing = apt.load_existing_packages(public, layout.prefix, layout.suite, layout.component, layout.archs, tmp)
    history = {}
    for arch in layout.archs:
        index = tmp / "debs" / layout.prefix / "dists" / layout.suite / layout.component / f"binary-{arch}" / "Packages"
        stanzas = parse_packages(index.read_text())
        for identity, stanza in parse_packages(existing[arch]).items():
            if identity[0] in layout.package_names and (
                identity not in stanzas or stanza_fields(stanza)["SHA256"] != stanza_fields(stanzas[identity])["SHA256"]
            ):
                raise ValueError(f"would lose or replace indexed package {identity}")
        history[arch] = "\n\n".join(history_stanza(s, config, files) for k, s in stanzas.items()
                                    if k[2] != layout.version)
    prepare_repository("apt", config.helper_images.apt, output / "apt-preview", current,
                       apt.repository_options(config, existing, history))


def build_rpm(config, files, public, tmp, output, signer):
    prefix = config.repositories["rpm"].prefix
    names = rpm.package_names(config)
    rpms = [p for p, *_ in files.values() if p.suffix == ".rpm"]
    old = rpm.load_existing_metadata(public, prefix, tmp / "live", [])
    retained = {}
    for entry in primary_packages(old):
        href = entry["href"]
        if entry["name"] not in names:
            retained[href] = entry["sha256"]
        elif Path(href).name not in files or files[Path(href).name][4] != entry["sha256"]:
            raise ValueError(f"would lose or replace indexed RPM {href}")
    options = dict(prefix=prefix, package_names=names, existing_package_keys=[f"{prefix}/{k}" for k in retained])
    prepare_repository("rpm", config.helper_images.rpm, tmp / "rpms", rpms, options,
                       existing_metadata=old, signer=signer)
    seed = tmp / "rpms" / prefix
    current, history = [], []
    expected = dict(retained)
    for path in rpms:
        href = path.name
        _, version, _, _, digest = files[href]
        if version == config.project.version:
            current.append(path)
        else:
            href = archive_path(config, rpm.ARCHIVE, version, path.name)
            relocate(seed, path.name, href)
            history.append(href)
        expected[href] = digest
        (seed / path.name).unlink()
    destination = output / "rpm-preview"
    prepare_repository("rpm", config.helper_images.rpm, destination, current, dict(options, history=history),
                       existing_metadata=seed, signer=signer)
    records = primary_packages(destination / prefix)
    if {r["href"]: r["sha256"] for r in records} != expected:
        raise ValueError("unexpected RPM index checksums")
    for record in records:
        if record["href"] not in retained:
            _, version, name, _, _ = files[Path(record["href"]).name]
            if (record["name"], record["version"]) != (name, version):
                raise ValueError("unexpected RPM package identity")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("config", "packages", "digests", "output"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--version", action="append", required=True)
    parser.add_argument("--rpm-fingerprint", required=True)
    args = parser.parse_args()
    config = load_config(args.config)
    versions = set(args.version) | {config.project.version}
    files = checked_files(config, args.packages, json.loads(args.digests.read_text()), versions)
    public = PublicRepository(config.bucket.url)
    if not re.fullmatch(r"[a-fA-F0-9]{40}", args.rpm_fingerprint):
        parser.error("supply the complete RPM key fingerprint")
    args.output.mkdir()
    with tempfile.TemporaryDirectory() as tmp:
        build_apt(config, files, public, Path(tmp), args.output)
        build_rpm(config, files, public, Path(tmp), args.output, GpgSigner(args.rpm_fingerprint))
    print(f"Verified {len(files)} packages across {len(versions)} releases. Local unsigned preview only.")


if __name__ == "__main__":
    main()
