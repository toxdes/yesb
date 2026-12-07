"""Build packages and release artifacts with Docker Buildx."""

import hashlib
import json
import re
import shlex
import shutil
import tempfile
import time
from pathlib import Path, PurePosixPath

from yesb import install
from yesb.config.model import DEB_RELATIONS, package_version
from yesb.helpers.container import sign_rpms
from yesb.process import git_revision, release_time, require_buildx, run
from yesb.signing import signer_from_env

PACKAGER = Path(__file__).with_name("package.py")
SYSUSERS_DIR = PurePosixPath("/usr/lib/sysusers.d")
TMPFILES_DIR = PurePosixPath("/usr/lib/tmpfiles.d")
SHELL_SHEBANG = re.compile(r"#! ?/bin/sh(?: .*)?")
DEB_TOOL_DEPENDS = {
    "systemd-sysusers": "systemd | systemd-standalone-sysusers | systemd-sysusers",
    "systemd-tmpfiles": "systemd | systemd-standalone-tmpfiles",
}


def systemd_config_commands(assets, root=""):
    """Return commands that apply shipped sysusers.d and tmpfiles.d files, users first.

    RPM and pacman apply these files through systemd file triggers, but only
    while systemd runs; dpkg has none. Packages run these after install.
    """
    commands = []
    if any(asset.dest.parent == SYSUSERS_DIR for asset in assets):
        commands.append(f"systemd-sysusers{root}")
    tmpfiles = sorted(shlex.quote(asset.dest.name) for asset in assets if asset.dest.parent == TMPFILES_DIR)
    if tmpfiles:
        commands.append(f"systemd-tmpfiles{root} --create {' '.join(tmpfiles)}")
    return commands


def after_shebang(key, script, lines):
    """Insert lines after the #!/bin/sh line of script."""
    shebang, _, body = script.partition("\n")
    if not SHELL_SHEBANG.fullmatch(shebang):
        raise RuntimeError(f"{key}: must start with #!/bin/sh to run sysusers.d and tmpfiles.d")
    return f"{shebang}\n{lines}{body}"


def deb_scripts(deb, assets):
    """Return maintainer scripts and the dependencies they add."""
    scripts = {name: path.read_text() for name, path in deb.scripts.items()}
    commands = systemd_config_commands(assets, root=' ${DPKG_ROOT:+--root="$DPKG_ROOT"}')
    if commands:
        body = "".join(f"    {command}\n" for command in commands)
        hook = f'case "$1" in\nconfigure|abort-upgrade|abort-deconfigure|abort-remove)\n{body}    ;;\nesac\n'
        postinst = scripts.get("postinst", "#!/bin/sh\nset -e\n")
        scripts["postinst"] = after_shebang("deb.scripts.postinst", postinst, hook)
    return scripts, [DEB_TOOL_DEPENDS[command.split()[0]] for command in commands]


def rpm_scriptlets(rpm, assets):
    """Render [rpm.scripts] as spec sections and return the post requirements they add.

    A shebang selects the interpreter; without one, rpm uses /bin/sh.
    """
    scripts = {name: path.read_text() for name, path in rpm.scripts.items()}
    commands = systemd_config_commands(assets)
    if commands:
        post = scripts.get("post", "#!/bin/sh\n")
        if not post.startswith("#!"):
            post = "#!/bin/sh\n" + post
        scripts["post"] = after_shebang("rpm.scripts.post", post, "".join(f"{command}\n" for command in commands))
    sections = []
    for name, body in scripts.items():
        header = f"%{name}"
        first, _, rest = body.partition("\n")
        if first.startswith("#!"):
            interpreter = first[2:].strip()
            if not interpreter or " " in interpreter:
                raise RuntimeError(f"rpm.scripts.{name}: shebang must name one interpreter without arguments")
            header, body = f"%{name} -p {interpreter}", rest
        sections.append(f"{header}\n{body.replace('%', '%%')}")
    requires = [f"/usr/bin/{command.split()[0]}" for command in commands]
    return "\n".join(sections), requires


DEP5_FORMAT = "https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/"


def deb_description(project):
    """The control Description: synopsis, then the long description when declared."""
    lines = [project.description]
    if project.long_description:
        lines += [f" {line}" if line.strip() else " ." for line in project.long_description.splitlines()]
    return "\n".join(lines)


def deb_changelog(project, package_name, timestamp):
    date = time.strftime("%a, %d %b %Y %H:%M:%S +0000", time.gmtime(timestamp))
    return (
        f"{package_name} ({package_version(project.version)}) unstable; urgency=medium\n\n"
        f"  * Release {project.version}.\n\n"
        f" -- {project.maintainer}  {date}\n"
    )


def deb_copyright(project):
    """A machine-readable copyright file; the license text comes from project.license_file."""
    header = [f"Format: {DEP5_FORMAT}", f"Upstream-Name: {project.name}"]
    if project.homepage or project.repository:
        header.append(f"Source: {project.homepage or project.repository}")
    files = ["Files: *", f"Copyright: {project.maintainer}", f"License: {project.license}"]
    if project.license_file:
        text = project.license_file.read_text().strip("\n").splitlines()
        files += [f" {line}" if line.strip() else " ." for line in text]
    return "\n".join(header) + "\n\n" + "\n".join(files) + "\n"


def rpm_changelog(project, release, timestamp):
    date = time.strftime("%a %b %d %Y", time.gmtime(timestamp))
    entry = f"* {date} {project.maintainer} - {package_version(project.version)}-{release}\n- Release {project.version}.\n"
    return entry.replace("%", "%%")


def package_spec(config):
    """Everything package.py needs, resolved on the host."""
    project, package = config.project, config.package
    built = config.built()
    timestamp = release_time(config.root)

    def assets(format):
        entries = package.assets_for(format)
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
        "package_version": package_version(project.version),
        "binary": package.binary,
        "description": project.description,
        "long_description": project.long_description,
        "maintainer": project.maintainer,
        "license": project.license,
        "source_date_epoch": timestamp,
        "archs": archs,
        "tar": {"assets": assets("tar")},
        "appimage": {"icon": optional(package.appimage_icon), "desktop": optional(package.appimage_desktop)},
    }
    if config.deb:
        scripts, depends = deb_scripts(config.deb, package.assets_for("deb"))
        relations = {field: list(config.deb.relations.get(field, ())) for field in DEB_RELATIONS.values()}
        relations["Depends"] = list(dict.fromkeys([*relations["Depends"], *depends]))
        spec["deb"] = {
            "package_name": config.deb.package_name,
            "description": deb_description(project),
            "changelog": deb_changelog(project, config.deb.package_name, timestamp),
            "copyright": deb_copyright(project),
            "relations": {field: values for field, values in relations.items() if values},
            "section": config.deb.section,
            "priority": config.deb.priority,
            "assets": assets("deb"),
            "scripts": scripts,
        }
    if config.rpm:
        scriptlets, requires = rpm_scriptlets(config.rpm, package.assets_for("rpm"))
        relations = {tag: list(values) for tag, values in config.rpm.relations.items()}
        if requires:
            relations["Requires(post)"] = requires
        spec["rpm"] = {
            "package_name": config.rpm.package_name,
            "release": config.rpm.release,
            "url": project.homepage or project.repository,
            "changelog": rpm_changelog(project, config.rpm.release, timestamp),
            "relations": relations,
            "assets": assets("rpm"),
            "scriptlets": scriptlets,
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


def sign_built_rpms(config, staging):
    """Sign built RPMs with GPG_KEY_ID, dated at the release time so rebuilds are identical."""
    rpms = [staging / artifact.file for artifact in config.built() if artifact.format == "rpm"]
    if not rpms:
        return
    signer = signer_from_env(release_time(config.root))
    if signer is None:
        print("GPG_KEY_ID is unset: RPMs are unsigned")
        return
    if config.rpm.helper_image is None:
        raise RuntimeError("rpm.helper_image: required to sign RPMs when GPG_KEY_ID is set")
    sign_rpms(config.rpm.helper_image, rpms, signer)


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
            sign_built_rpms(config, staging)
        copy_declared_artifacts(config, staging)
        missing = [name for name in files if not (staging / name).is_file()]
        if missing:
            raise RuntimeError(f"build did not produce: {', '.join(missing)}")
        if config.aur and config.aur.git:
            shutil.copy2(config.aur.git, staging / config.aur.git.name)
        write_checksums(staging, files)
        if config.install:
            (staging / "install").write_text(install.script(config))
            (staging / "install").chmod(0o755)
        replace_output(staging, output_dir)
    finally:
        if staging.exists():
            shutil.rmtree(staging)

    print(f"\nPackages ({output_dir}):")
    for artifact in sorted(output_dir.iterdir()):
        if artifact.is_file():
            print(f"  {artifact.name:<45s} {artifact.stat().st_size:>8,} bytes")
