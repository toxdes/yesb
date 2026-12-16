"""RPM repository layout and indexes. Runs on the host and in the Fedora helper."""

import gzip
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath


RPMMD = "http://linux.duke.edu/metadata/repo"
COMMON = "http://linux.duke.edu/metadata/common"


def rpm_package_name(path):
    """Read the name from Yesb's name-version-release.arch.rpm convention."""
    parts = PurePosixPath(path).name.rsplit("-", 2)
    if len(parts) != 3 or not all(parts) or not parts[-1].endswith(".rpm"):
        raise RuntimeError(f"Unexpected RPM filename: {path}")
    return parts[0]


def metadata_records(repomd):
    records = {}
    for entry in ET.parse(repomd).getroot().findall(f"{{{RPMMD}}}data"):
        kind = entry.get("type")
        if kind not in {"primary", "filelists", "other"}:
            continue
        location = entry.find(f"{{{RPMMD}}}location")
        href = location.get("href", "") if location is not None else ""
        path = PurePosixPath(href)
        if (
            path.is_absolute() or ".." in path.parts or "\\" in href
            or len(path.parts) != 2 or path.parts[0] != "repodata"
            or kind in records
        ):
            raise RuntimeError(f"Unsafe or duplicate RPM metadata location: {href}")
        records[kind] = (href, entry)
    if set(records) != {"primary", "filelists", "other"}:
        raise RuntimeError("RPM repository is missing primary, filelists or other metadata")
    return records


def retained_rpm_paths(prefix, keys, package_names):
    retained = []
    for key in keys:
        relative = key.removeprefix(prefix.rstrip("/") + "/")
        path = PurePosixPath(relative)
        if (
            relative == key or path.is_absolute() or ".." in path.parts
            or "\n" in relative or "\r" in relative or "\\" in relative
        ):
            raise RuntimeError(f"Unsafe RPM object key: {key}")
        if rpm_package_name(relative) not in package_names:
            retained.append(relative)
    return retained


def primary_packages(rpm_dir):
    """Name, version, location, and SHA-256 of each package in a repository's primary metadata."""
    href, _entry = metadata_records(rpm_dir / "repodata/repomd.xml")["primary"]
    with gzip.open(rpm_dir / href, "rb") as body:
        root = ET.parse(body).getroot()
    packages = []
    for entry in root.findall(f"{{{COMMON}}}package"):
        checksum = entry.find(f"{{{COMMON}}}checksum")
        packages.append({
            "name": entry.findtext(f"{{{COMMON}}}name"),
            "version": entry.find(f"{{{COMMON}}}version").get("ver"),
            "href": entry.find(f"{{{COMMON}}}location").get("href"),
            "sha256": checksum.text if checksum is not None and checksum.get("type") == "sha256" else None,
        })
    return packages


def relocate(rpm_dir, href, moved):
    """Change one package's location in primary metadata."""
    primary, _entry = metadata_records(rpm_dir / "repodata/repomd.xml")["primary"]
    path = rpm_dir / primary
    with gzip.open(path, "rt", encoding="utf-8") as body:
        text = body.read()
    old, new = f'<location href="{href}"/>', f'<location href="{moved}"/>'
    if text.count(old) != 1:
        raise RuntimeError(f"RPM metadata has no single location for {href}")
    with gzip.open(path, "wt", encoding="utf-8") as body:
        body.write(text.replace(old, new))


def validate_package_locations(rpm_dir, expected):
    href, _entry = metadata_records(rpm_dir / "repodata/repomd.xml")["primary"]
    with gzip.open(rpm_dir / href, "rb") as body:
        root = ET.parse(body).getroot()
    actual = [entry.get("href") for entry in root.findall(f"{{{COMMON}}}package/{{{COMMON}}}location")]
    if len(actual) != len(expected) or set(actual) != set(expected):
        raise RuntimeError("Generated RPM metadata does not match the required package set")


def history_paths(paths):
    """Validate history locations: root files, gh/<tag>/ or gh/<repo>/<tag>/."""
    for href in paths:
        path = PurePosixPath(href)
        if (
            path.is_absolute() or ".." in path.parts or "\\" in href or "\n" in href
            or path.as_posix() != href or "\r" in href or not path.name.endswith(".rpm")
            or not (len(path.parts) == 1 or (len(path.parts) in (3, 4) and path.parts[0] == "gh"))
        ):
            raise RuntimeError(f"Unsafe RPM history location: {href}")
    return list(paths)


def build_repo(root_dir, rpms, prefix, package_names, *, existing_metadata=None, existing_package_keys=(), history=()):
    rpm_dir = root_dir / prefix
    rpm_dir.mkdir(parents=True, exist_ok=True)

    for path in rpm_dir.iterdir():
        if (
            path.is_file()
            and path.suffix == ".rpm"
            and rpm_package_name(path.name) in package_names
        ):
            path.unlink()

    current_rpms = []
    for rpm in rpms:
        destination = rpm_dir / rpm.name
        shutil.copy2(rpm, destination)
        current_rpms.append(destination)

    expected = retained_rpm_paths(prefix, existing_package_keys, package_names) + history_paths(history)
    expected.extend(rpm.name for rpm in rpms)
    command = ["createrepo_c", "--general-compress-type", "gz", "--error-exit-val"]
    with tempfile.TemporaryDirectory(prefix="yesb-rpm-index-") as directory:
        if existing_metadata is not None:
            pkglist = Path(directory) / "packages.txt"
            pkglist.write_text("\n".join(sorted(expected)) + "\n")
            # immutable filenames let createrepo reuse metadata without payloads
            command.extend([
                "--update", "--skip-stat", "--update-md-path", str(existing_metadata),
                "--pkglist", str(pkglist),
            ])
        subprocess.run([*command, str(rpm_dir)], check=True, stdout=sys.stderr)
    validate_package_locations(rpm_dir, expected)
