"""Build packages and release artifacts with Docker Buildx."""

import hashlib
import json
import shlex
import shutil
import tempfile
from pathlib import Path, PurePosixPath

from yesb.process import git_revision, require_buildx, run

PACKAGER = Path(__file__).with_name("package.py")
SYSUSERS_DIR = PurePosixPath("/usr/lib/sysusers.d")
TMPFILES_DIR = PurePosixPath("/usr/lib/tmpfiles.d")
SYSUSERS_DEPENDS = "systemd | systemd-standalone-sysusers | systemd-sysusers"
TMPFILES_DEPENDS = "systemd | systemd-standalone-tmpfiles"


def deb_postinst(assets):
    """Return the postinst that applies shipped sysusers.d and tmpfiles.d files, and its dependencies.

    RPM and pacman apply these files through systemd file triggers; dpkg has none.
    """
    sysusers = any(asset.dest.parent == SYSUSERS_DIR for asset in assets)
    tmpfiles = sorted(shlex.quote(asset.dest.name) for asset in assets if asset.dest.parent == TMPFILES_DIR)
    commands, depends = [], []
    if sysusers:
        commands.append('systemd-sysusers ${DPKG_ROOT:+--root="$DPKG_ROOT"}')
        depends.append(SYSUSERS_DEPENDS)
    if tmpfiles:
        commands.append(f'systemd-tmpfiles ${{DPKG_ROOT:+--root="$DPKG_ROOT"}} --create {" ".join(tmpfiles)}')
        depends.append(TMPFILES_DEPENDS)
    if not commands:
        return None, depends
    body = "\n".join(f"    {command}" for command in commands)
    script = f'''#!/bin/sh
set -e
case "$1" in
configure|abort-upgrade|abort-deconfigure|abort-remove)
{body}
    ;;
esac
'''
    return script, depends


def package_spec(config):
    """Everything package.py needs, resolved on the host."""
    project, package = config.project, config.package
    built = config.built()

    def assets(entries):
        return [{"source": str(asset.source), "dest": str(asset.dest), "mode": asset.mode} for asset in entries]

    def optional(path):
        return str(path) if path else None

    archs = {}
    for artifact in built:
        arch = archs.setdefault(artifact.arch.deb, {"deb": artifact.arch.deb, "rpm": artifact.arch.rpm, "files": {}})
        arch["files"][artifact.format] = artifact.file
    spec = {
        "id": project.id,
        "version": project.version,
        "binary": package.binary,
        "description": project.description,
        "maintainer": project.maintainer,
        "license": project.license,
        "archs": archs,
        "archive": {"assets": assets(package.archive_assets)},
        "appimage": {"icon": optional(package.appimage_icon), "desktop": optional(package.appimage_desktop)},
    }
    if config.deb:
        postinst, depends = deb_postinst(package.deb_assets)
        spec["deb"] = {
            "package_name": config.deb.package_name,
            "depends": list(dict.fromkeys([*config.deb.depends, *depends])),
            "section": config.deb.section,
            "priority": config.deb.priority,
            "assets": assets(package.deb_assets),
            "postinst": postinst,
        }
    if config.rpm:
        spec["rpm"] = {
            "package_name": config.rpm.package_name,
            "release": config.rpm.release,
            "requires": list(config.rpm.requires),
            "assets": assets(package.rpm_assets),
        }
    return spec


def flatten_output(output_dir):
    """Move files emitted in per-platform directories to output_dir."""
    for child in sorted(output_dir.iterdir()):
        if not child.is_dir():
            continue
        for artifact in child.iterdir():
            if not artifact.is_file():
                raise RuntimeError(f"unexpected nested build output: {artifact.relative_to(output_dir)}")
            destination = output_dir / artifact.name
            if destination.exists():
                raise RuntimeError(f"build platforms produced the same file: {artifact.name}")
            shutil.move(artifact, destination)
        child.rmdir()


def copy_declared_artifacts(config, output_dir):
    """Copy [artifacts.<id>] files that have a source into the build output."""
    for artifact in config.artifacts.values():
        if artifact.source is None:
            continue
        if not artifact.source.is_file():
            raise RuntimeError(f"artifacts.{artifact.id}.source: not found: {artifact.source}")
        destination = output_dir / artifact.file
        if destination.exists():
            raise RuntimeError(f"build output already contains artifact: {artifact.file}")
        shutil.copy2(artifact.source, destination)


def write_checksums(output_dir, files):
    """Write NAME.sha256 for each file, plus SHA256SUMS."""
    sums = []
    for name in sorted(files):
        line = f"{hashlib.sha256((output_dir / name).read_bytes()).hexdigest()}  {name}"
        (output_dir / f"{name}.sha256").write_text(line + "\n")
        sums.append(line)
    if sums:
        (output_dir / "SHA256SUMS").write_text("\n".join(sums) + "\n")


def replace_output(source, destination):
    """Replace the previous output only after the new build is complete."""
    backup = Path(tempfile.mkdtemp(prefix=f".{destination.name}-backup-", dir=destination.parent))
    backup.rmdir()
    had_destination = destination.exists()
    try:
        if had_destination:
            destination.rename(backup)
        source.rename(destination)
    except Exception:
        if had_destination and backup.exists() and not destination.exists():
            backup.rename(destination)
        raise
    if had_destination:
        shutil.rmtree(backup) if backup.is_dir() else backup.unlink()


def run_packager(config, staging):
    """Build packages for every platform with Buildx into staging."""
    settings = config.build
    if not settings.dockerfile.is_file():
        raise RuntimeError(f"build.dockerfile: not a file: {settings.dockerfile}")
    build_args = {"VERSION": config.project.version, "GIT_SHA": git_revision(settings.context), **settings.args}
    if any(artifact.format == "appimage" for artifact in config.built()):
        build_args["INCLUDE_APPIMAGE"] = "1"
    require_buildx(settings.archs)
    with tempfile.TemporaryDirectory(prefix="yesb-packager-") as packager:
        shutil.copy2(PACKAGER, Path(packager) / "package.py")
        (Path(packager) / "package-spec.json").write_text(json.dumps(package_spec(config), indent=2))
        command = ["docker", "buildx", "build", "--platform", ",".join(arch.platform for arch in settings.archs)]
        for key, value in build_args.items():
            command += ["--build-arg", f"{key}={value}"]
        command += [
            "--build-context",
            f"yesb={packager}",
            "--output",
            f"type=local,dest={staging}",
            "--progress=plain",
            "-f",
            str(settings.dockerfile),
            str(settings.context),
        ]
        print(f"\nBuilding {config.project.id} for {', '.join(arch.platform for arch in settings.archs)} ...\n")
        run(command)
    flatten_output(staging)


def build(config):
    """Build used packages and copy declared artifacts into the output directory."""
    built = config.built()
    files = [artifact.file for artifact in built]
    files += [artifact.file for artifact in config.artifacts.values() if artifact.source is not None]
    if not files:
        raise RuntimeError("nothing to build: add [deb], [rpm], or artifacts that a destination uses")

    output_dir = config.build.output_dir
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{output_dir.name}-build-", dir=output_dir.parent))
    try:
        if built:
            run_packager(config, staging)
        copy_declared_artifacts(config, staging)
        missing = [name for name in files if not (staging / name).is_file()]
        if missing:
            raise RuntimeError(f"build did not produce: {', '.join(missing)}")
        if config.aur and config.aur.git_pkgbuild:
            shutil.copy2(config.aur.git_pkgbuild, staging / config.aur.git_pkgbuild.name)
        write_checksums(staging, files)
        replace_output(staging, output_dir)
    finally:
        if staging.exists():
            shutil.rmtree(staging)

    print(f"\nPackages ({output_dir}):")
    for artifact in sorted(output_dir.iterdir()):
        if artifact.is_file():
            print(f"  {artifact.name:<45s} {artifact.stat().st_size:>8,} bytes")
