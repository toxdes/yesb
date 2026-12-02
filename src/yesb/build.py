"""Build packages and release artifacts with Docker Buildx."""

import hashlib
import json
import shutil
import tempfile
from pathlib import Path

from yesb.config import Arch
from yesb.process import git_revision, require_buildx, run

PACKAGER = Path(__file__).with_name("package.py")
PACKAGE_SUFFIXES = (".deb", ".rpm", ".AppImage", ".tar.gz")


def package_spec(config, include_appimage):
    """Everything package.py needs, resolved on the host."""
    project, package = config.project, config.package

    def assets(entries):
        return [{"source": str(asset.source), "dest": str(asset.dest), "mode": asset.mode} for asset in entries]

    def optional(path):
        return str(path) if path else None

    return {
        "id": project.id,
        "version": project.version,
        "binary": package.binary,
        "description": project.description,
        "maintainer": project.maintainer,
        "license": project.license,
        "archs": {
            arch.deb: {"deb": arch.deb, "rpm": arch.rpm, "files": vars(config.package_files(arch))} for arch in Arch
        },
        "deb": {
            "package_name": config.deb.package_name,
            "depends": list(config.deb.depends),
            "section": config.deb.section,
            "priority": config.deb.priority,
            "assets": assets(package.deb_assets),
        },
        "rpm": {
            "package_name": config.rpm.package_name,
            "release": config.rpm.release,
            "requires": list(config.rpm.requires),
            "assets": assets(package.rpm_assets),
        },
        "archive": {"assets": assets(package.archive_assets)},
        "appimage": {
            "enabled": include_appimage,
            "icon": optional(package.appimage_icon),
            "desktop": optional(package.appimage_desktop),
        },
    }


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


def copy_release_artifacts(config, output_dir):
    """Copy externally built release artifacts into the build output."""
    for artifact in config.artifacts:
        if artifact.source is None:
            continue
        if not artifact.source.is_file():
            raise RuntimeError(f"release artifact source not found: {artifact.source}")
        destination = output_dir / artifact.name
        if destination.exists():
            raise RuntimeError(f"build output already contains release artifact: {artifact.name}")
        shutil.copy2(artifact.source, destination)


def expected_files(config, include_appimage):
    names = []
    for arch in config.build.archs:
        files = config.package_files(arch)
        names += [files.deb, files.rpm, files.archive]
        if include_appimage:
            names.append(files.appimage)
    names += [artifact.name for artifact in config.artifacts if artifact.source is not None]
    return names


def write_checksums(output_dir, artifact_names):
    """Write NAME.sha256 for each package and release artifact, plus SHA256SUMS."""
    sums = []
    for path in sorted(output_dir.iterdir()):
        if not path.is_file() or not (path.name in artifact_names or path.name.endswith(PACKAGE_SUFFIXES)):
            continue
        line = f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}"
        path.with_name(f"{path.name}.sha256").write_text(line + "\n")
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


def build(config, *, include_appimage=False):
    if config.deb is None or config.rpm is None:
        raise RuntimeError("build: add [deb] and [rpm] sections")
    settings = config.build
    if not settings.dockerfile.is_file():
        raise RuntimeError(f"build.dockerfile: not a file: {settings.dockerfile}")
    build_args = {"VERSION": config.project.version, "GIT_SHA": git_revision(settings.context), **settings.args}
    if include_appimage:
        build_args["INCLUDE_APPIMAGE"] = "1"
    include_appimage = build_args.get("INCLUDE_APPIMAGE") == "1"
    require_buildx(settings.archs)

    output_dir = settings.output_dir
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{output_dir.name}-build-", dir=output_dir.parent))
    packager = Path(tempfile.mkdtemp(prefix="yesb-packager-"))
    try:
        shutil.copy2(PACKAGER, packager / "package.py")
        (packager / "package-spec.json").write_text(json.dumps(package_spec(config, include_appimage), indent=2))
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
        copy_release_artifacts(config, staging)
        names = expected_files(config, include_appimage)
        missing = [name for name in names if not (staging / name).is_file()]
        if missing:
            raise RuntimeError(f"build did not produce: {', '.join(missing)}")
        if config.aur and config.aur.git_pkgbuild:
            shutil.copy2(config.aur.git_pkgbuild, staging / config.aur.git_pkgbuild.name)
        write_checksums(staging, {artifact.name for artifact in config.artifacts})
        replace_output(staging, output_dir)
    finally:
        shutil.rmtree(packager, ignore_errors=True)
        if staging.exists():
            shutil.rmtree(staging)

    print(f"\nPackages ({output_dir}):")
    for artifact in sorted(output_dir.iterdir()):
        if artifact.is_file():
            print(f"  {artifact.name:<45s} {artifact.stat().st_size:>8,} bytes")
