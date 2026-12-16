#!/usr/bin/env python3
"""Stage original or reconstructed Linux packages locally from reviewed archive reports."""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ARCHES = {"amd64": ("x86_64", 62), "arm64": ("aarch64", 183)}
YESB = Path(__file__).resolve().parents[2]


def git(*args, cwd=None):
    return subprocess.check_output(["git", *args], cwd=cwd).decode().strip()


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def filename(value):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]*", value):
        raise ValueError(f"unsafe name: {value!r}")
    return value


def extract(archive, binary, arch):
    with tarfile.open(archive, "r:gz") as tar:
        matches = [m for m in tar if m.name.removeprefix("./") == f"usr/bin/{binary}"]
        if len(matches) != 1 or not matches[0].isfile() or not matches[0].mode & 0o111:
            raise ValueError(f"{archive}: expected one executable regular file")
        data = tar.extractfile(matches[0]).read()
    if data[:6] != b"\x7fELF\x02\x01" or int.from_bytes(data[18:20], "little") != ARCHES[arch][1]:
        raise ValueError(f"{archive}: unexpected ELF architecture")
    return data


def recover(row, arch, inputs, originals, output, image):
    tag = row["tag"]
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag) or row.get("error"):
        raise ValueError(f"invalid release: {tag}")
    commit = git("rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
    if commit != row["commit"]:
        raise ValueError(f"{tag}: commit differs from reviewed report")
    config = git("show", f"{commit}:release.toml")
    cfg = tomllib.loads(config)
    project = cfg["project"]
    version = tag[1:]
    if git("show", f"{commit}:{project['version_file']}") != version:
        raise ValueError("version mismatch")
    package = cfg.get("package", {})
    if any(package.get(k, {}).get("assets") for k in ("deb", "rpm")):
        raise ValueError("additional package assets require manual review")
    name = filename(project["id"])
    binary = filename(package.get("binary", name))
    rpm_arch = ARCHES[arch][0]
    release = filename(str(cfg["rpm"].get("release", 1)))
    deb_name = filename(cfg["deb"].get("package_name", name))
    rpm_name = filename(cfg["rpm"].get("package_name", name))
    deb = f"{deb_name}_{version}_{arch}.deb"
    rpm = f"{rpm_name}-{version}-{release}.{rpm_arch}.rpm"
    archive = inputs / f"{name}_{version}_{arch}.tar.gz"
    digest = sha(archive)
    if row["assets"][archive.name]["digest"] != "sha256:" + digest:
        raise ValueError(f"{archive}: archive checksum mismatch")
    data = extract(archive, binary, arch)
    revision = git("rev-parse", f"{commit}:yesb")
    script = subprocess.check_output(["git", "show", f"{revision}:package.py"], cwd=YESB)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src, dest = root / "build", root / "output"
        src.mkdir()
        dest.mkdir()
        (src / "release.toml").write_text(config)
        (src / "package.py").write_bytes(script)
        (src / binary).write_bytes(data)
        original = deb in originals or rpm in originals
        if original:
            for file in (deb, rpm):
                if sha(inputs / file) != originals[file]:
                    raise ValueError(f"{file}: original checksum mismatch")
                shutil.copyfile(inputs / file, dest / file)
        elif any((inputs / f).exists() for f in (deb, rpm)):
            raise ValueError("unverified original present")
        docker = ["docker", "run", "--rm", "--network=none", "--platform", f"linux/{arch}",
                  "-v", f"{src}:/build:ro", "-v", f"{dest}:/output", "-e", f"VERSION={version}",
                  "-e", f"TARGETARCH={arch}", image]
        if not original:
            subprocess.run([*docker, "python3", "/build/package.py"], check=True)
        for file in (deb, rpm):
            path = dest / file
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"{file}: expected a regular package file")
        subprocess.run([*docker, "bash", "-euo", "pipefail", "-c", """
            cd /output
            test "$(dpkg-deb -f "$1" Package)" = "$4"
            test "$(dpkg-deb -f "$1" Version)" = "$VERSION"
            test "$(dpkg-deb -f "$1" Architecture)" = "$TARGETARCH"
            test "$(rpm -qp --qf '%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}.rpm' "$2")" = "$2"
            dpkg-deb --fsys-tarfile "$1" | tar -xOf - "./usr/bin/$3" | cmp - "/build/$3"
            rpm2cpio "$2" | cpio --quiet -i --to-stdout "./usr/bin/$3" | cmp - "/build/$3"
        """, "verify", deb, rpm, binary, deb_name], check=True)
        target = output / tag / arch
        target.mkdir(parents=True)
        for file in (deb, rpm):
            shutil.copyfile(dest / file, target / file)
        result = dict(tag=tag, arch=arch, commit=commit, packager=revision, image=image,
                      source="original" if original else "reconstructed", archive_sha256=digest,
                      binary_sha256=hashlib.sha256(data).hexdigest(),
                      packages={f: sha(target / f) for f in (deb, rpm)})
        (target / "provenance.json").write_text(json.dumps(result, indent=2) + "\n")
        print(tag, arch, result["source"], "verified", flush=True)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("report", "inputs", "output"):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument("--originals", type=Path, help="JSON mapping original filenames to SHA-256")
    parser.add_argument("--tag", action="append", required=True)
    parser.add_argument("--arch", choices=ARCHES, action="append")
    args = parser.parse_args()
    rows = {r["tag"]: r for r in json.loads(args.report.read_text())["releases"]}
    originals = json.loads(args.originals.read_text()) if args.originals else {}
    arches = args.arch or ARCHES
    images = {a: subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}",
                                         f"yesb-recovery:{a}"], text=True).strip() for a in arches}
    args.output.mkdir()
    with ThreadPoolExecutor(3) as pool:
        tasks = [pool.submit(recover, rows[t], a, args.inputs, originals, args.output, images[a])
                 for t in dict.fromkeys(args.tag) for a in dict.fromkeys(arches)]
        results = [task.result() for task in tasks]
    (args.output / "report.json").write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
