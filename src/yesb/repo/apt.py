"""APT repository layout and indexes. Runs on the host and in the Debian helper."""

import email.parser
import gzip
import shutil
import subprocess
from datetime import datetime, timezone

from yesb.checksum import compute_hashes


def stanza_fields(stanza):
    fields = {}
    for line in stanza.splitlines():
        if ": " in line:
            key, value = line.split(": ", 1)
            fields[key] = value
    return fields


def parse_packages(content):
    """Return package stanzas keyed by package, architecture, and version."""
    stanzas = {}
    for raw in content.split("\n\n"):
        stanza = raw.strip()
        if not stanza:
            continue
        fields = stanza_fields(stanza)
        identity = (fields.get("Package"), fields.get("Architecture"), fields.get("Version"))
        if all(identity):
            stanzas[identity] = stanza
    return stanzas


def merge_packages(existing, current, package_name=None, history=""):
    """Merge indexes: this project's entries become current plus history; others are kept."""
    merged = parse_packages(existing)
    if package_name:
        merged = {identity: stanza for identity, stanza in merged.items() if identity[0] != package_name}
    merged.update(parse_packages(history))
    merged.update(parse_packages(current))
    return "\n\n".join(merged[key] for key in sorted(merged)) + ("\n" if merged else "")


def parse_control(deb_path):
    result = subprocess.run(
        ["dpkg-deb", "-f", str(deb_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    parser = email.parser.HeaderParser()
    msg = parser.parsestr(result.stdout)
    return dict(msg)


def build_repo(
    root_dir,
    debs,
    *,
    prefix,
    component,
    suite,
    archs,
    package_name,
    origin,
    label,
    existing_packages=None,
    history=None,
):
    prefix_dir = root_dir / prefix
    pool_dir = prefix_dir / "pool" / component / package_name[0] / package_name
    pool_dir.mkdir(parents=True, exist_ok=True)

    for deb in debs:
        shutil.copy2(deb, pool_dir / deb.name)

    for arch in archs:
        bins_dir = prefix_dir / "dists" / suite / component / f"binary-{arch}"
        bins_dir.mkdir(parents=True, exist_ok=True)

        arch_debs = [pool_dir / d.name for d in debs if d.name.endswith(f"_{arch}.deb")]
        if not arch_debs:
            continue

        entries = []
        for deb_path in sorted(arch_debs):
            control = parse_control(deb_path)
            rel_name = (
                f"pool/{component}/{package_name[0]}/{package_name}/{deb_path.name}"
            )
            md5, sha1, sha256, size = compute_hashes(deb_path)

            control["Filename"] = rel_name
            control["Size"] = str(size)
            control["MD5sum"] = md5
            control["SHA1"] = sha1
            control["SHA256"] = sha256

            entries.append("\n".join(f"{k}: {v}" for k, v in control.items()))

        content = "\n\n".join(entries) + "\n"
        content = merge_packages(
            (existing_packages or {}).get(arch, ""), content, package_name, (history or {}).get(arch, "")
        )
        (bins_dir / "Packages").write_text(content)
        with gzip.open(bins_dir / "Packages.gz", "wt") as fp:
            fp.write(content)

    dist_dir = prefix_dir / "dists" / suite
    build_release(
        dist_dir,
        suite=suite,
        component=component,
        archs=archs,
        origin=origin,
        label=label,
    )


def build_release(dist_dir, *, suite, component, archs, origin, label):
    now = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S UTC")
    lines = [
        f"Origin: {origin}",
        f"Label: {label}",
        f"Suite: {suite}",
        f"Codename: {suite}",
        f"Architectures: {' '.join(archs)}",
        f"Components: {component}",
        f"Description: {label} apt repository",
        f"Date: {now}",
    ]

    meta = [f for f in sorted(dist_dir.rglob("*")) if f.is_file()]

    md5_lines = []
    sha1_lines = []
    sha256_lines = []

    for fpath in meta:
        rel = str(fpath.relative_to(dist_dir))
        md5, sha1, sha256, size = compute_hashes(fpath)
        md5_lines.append(f" {md5} {size} {rel}")
        sha1_lines.append(f" {sha1} {size} {rel}")
        sha256_lines.append(f" {sha256} {size} {rel}")

    if md5_lines:
        lines.append("MD5Sum:")
        lines.extend(md5_lines)
    if sha1_lines:
        lines.append("SHA1:")
        lines.extend(sha1_lines)
    if sha256_lines:
        lines.append("SHA256:")
        lines.extend(sha256_lines)

    (dist_dir / "Release").write_text("\n".join(lines) + "\n")
