"""Build packages and release artifacts with Docker Buildx."""

import hashlib
import json
import re
import shlex
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath

from yesb import apk, install, package
from yesb.config.model import DEB_RELATIONS, INSTALL_SCRIPT, apk_version, package_version
from yesb.helpers.container import build_package, sign_rpms
from yesb.process import git_revision, release_time, require_buildx, run
from yesb.progress import size
from yesb.signing import signer_from_env

APPIMAGE = Path(__file__).with_name("appimage.py")
SYSUSERS_DIR = PurePosixPath("/usr/lib/sysusers.d")
TMPFILES_DIR = PurePosixPath("/usr/lib/tmpfiles.d")
SHELL_SHEBANG = re.compile(r"#! ?/bin/sh(?: .*)?")
DEB_TOOL_DEPENDS = {
    "systemd-sysusers": "systemd | systemd-standalone-sysusers | systemd-sysusers",
    "systemd-tmpfiles": "systemd | systemd-standalone-tmpfiles",
}


def systemd_config_commands(paths, root=""):
    """Return commands that apply the installed sysusers.d and tmpfiles.d files, users first.

    RPM and pacman apply these files through systemd file triggers, but only
    while systemd runs; dpkg has none. Packages run these after install.
    """
    commands = []
    if any(path.parent == SYSUSERS_DIR for path in paths):
        commands.append(f"systemd-sysusers{root}")
    tmpfiles = sorted(shlex.quote(path.name) for path in paths if path.parent == TMPFILES_DIR)
    if tmpfiles:
        commands.append(f"systemd-tmpfiles{root} --create {' '.join(tmpfiles)}")
    return commands


def after_shebang(key, script, lines):
    """Insert lines after the #!/bin/sh line of script."""
    shebang, _, body = script.partition("\n")
    if not SHELL_SHEBANG.fullmatch(shebang):
        raise RuntimeError(f"{key}: must start with #!/bin/sh to run sysusers.d and tmpfiles.d")
    return f"{shebang}\n{lines}{body}"


def deb_scripts(deb, paths):
    """Return maintainer scripts and the dependencies they add."""
    scripts = {name: path.read_text() for name, path in deb.scripts.items()}
    commands = systemd_config_commands(paths, root=' ${DPKG_ROOT:+--root="$DPKG_ROOT"}')
    if commands:
        body = "".join(f"    {command}\n" for command in commands)
        hook = f'case "$1" in\nconfigure|abort-upgrade|abort-deconfigure|abort-remove)\n{body}    ;;\nesac\n'
        postinst = scripts.get("postinst", "#!/bin/sh\nset -e\n")
        scripts["postinst"] = after_shebang("deb.scripts.postinst", postinst, hook)
    return scripts, [DEB_TOOL_DEPENDS[command.split()[0]] for command in commands]


def rpm_scriptlets(rpm, paths):
    """Render [rpm.scripts] as spec sections and return the post requirements they add.

    A shebang selects the interpreter; without one, rpm uses /bin/sh.
    """
    scripts = {name: path.read_text() for name, path in rpm.scripts.items()}
    commands = systemd_config_commands(paths)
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


def package_spec(config, paths):
    """Everything yesb.package needs, resolved on the host. paths are the installed files."""
    project = config.project
    timestamp = release_time(config.root)
    archs = {}
    for artifact in config.built():
        if artifact.format != "appimage":
            arch = archs.setdefault(artifact.arch.deb, {"deb": artifact.arch.deb, "rpm": artifact.arch.rpm, "files": {}})
            arch["files"][artifact.format] = artifact.file
    spec = {
        "id": project.id,
        "version": project.version,
        "package_version": package_version(project.version),
        "description": project.description,
        "long_description": project.long_description,
        "maintainer": project.maintainer,
        "license": project.license,
        "source_date_epoch": timestamp,
        "archs": archs,
    }
    if config.deb:
        scripts, depends = deb_scripts(config.deb, paths)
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
            "scripts": scripts,
        }
    if config.rpm:
        scriptlets, requires = rpm_scriptlets(config.rpm, paths)
        relations = {tag: list(values) for tag, values in config.rpm.relations.items()}
        if requires:
            relations["Requires(post)"] = requires
        spec["rpm"] = {
            "package_name": config.rpm.package_name,
            "release": config.rpm.release,
            "url": project.homepage or project.repository,
            "changelog": rpm_changelog(project, config.rpm.release, timestamp),
            "relations": relations,
            "scriptlets": scriptlets,
        }
    if config.apk:
        spec["apk"] = {
            "package_name": config.apk.package_name,
            "version": apk_version(project.version, config.apk.release),
            "url": project.homepage or project.repository,
            "depends": list(config.apk.depends),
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
    """Copy [artifacts.<name>] files that have a source into the build output."""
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


def buildx(config, output, target=None, yesb=None):
    """Run docker buildx for every platform; output is a --output value."""
    settings = config.build
    build_args = {"VERSION": config.project.version, "GIT_SHA": git_revision(settings.context), **settings.args}
    command = ["docker", "buildx", "build", "--platform", ",".join(arch.platform for arch in settings.archs)]
    for key, value in build_args.items():
        command += ["--build-arg", f"{key}={value}"]
    if target:
        command += ["--target", target]
    if yesb:
        command += ["--build-context", f"yesb={yesb}"]
    command += ["--output", output, "--progress=plain", "-f", str(settings.dockerfile), str(settings.context)]
    run(command)


def installed_paths(tree):
    """Package paths of the files and links below tree."""
    paths = set()
    for path in tree.rglob("*"):
        mode = path.lstat().st_mode
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
            raise RuntimeError(f"the Dockerfile's last stage exports a special file: /{path.relative_to(tree)}")
        if not stat.S_ISDIR(mode):
            paths.add(PurePosixPath("/", path.relative_to(tree)))
    if not paths:
        raise RuntimeError("the Dockerfile's last stage exports no files")
    return paths


def platform_tree(trees, arch, archs):
    """The export of arch. BuildKit before 0.23 ignores platform-split for one platform and exports flat."""
    split = trees / arch.platform.replace("/", "_")
    return trees if len(archs) == 1 and not split.is_dir() else split


def build_appimages(config, staging, workdir):
    """Build the Dockerfile's appimage stage with appimage.py and its spec as the yesb context."""
    appimage = config.package.appimage
    context = workdir / "yesb"
    context.mkdir()
    shutil.copy2(APPIMAGE, context / "appimage.py")
    spec = {
        "binary": str(appimage.binary),
        "icon": appimage.icon and str(appimage.icon),
        "desktop": appimage.desktop and str(appimage.desktop),
        "files": {artifact.arch.deb: artifact.file for artifact in config.built() if artifact.format == "appimage"},
    }
    (context / "appimage-spec.json").write_text(json.dumps(spec, indent=2))
    buildx(config, f"type=local,dest={staging},platform-split=true", target="appimage", yesb=context)
    flatten_output(staging)


def run_packager(config, staging):
    """Export the installed files of every platform and package them; AppImages come from the appimage stage."""
    settings = config.build
    if not settings.dockerfile.is_file():
        raise RuntimeError(f"build.dockerfile: not a file: {settings.dockerfile}")
    require_buildx(settings.archs)
    built = config.built()
    print(f"building {config.project.id} {config.project.version} for {' '.join(arch.platform for arch in settings.archs)}")
    with tempfile.TemporaryDirectory(prefix="yesb-build-") as directory:
        workdir = Path(directory)
        if any(artifact.format == "appimage" for artifact in built):
            build_appimages(config, staging, workdir)
        if all(artifact.format == "appimage" for artifact in built):
            return
        tree = export_trees(config, workdir / "trees")
        spec = package_spec(config, set().union(*(installed_paths(path) for path in tree.values())))
        spec_path = workdir / "spec.json"
        spec_path.write_text(json.dumps(spec, indent=2))
        images = {"deb": config.helper_images.apt, "rpm": config.helper_images.rpm}
        apk_tree = tree
        if config.apk and config.apk.stage:
            apk_tree = export_trees(config, workdir / "apk-trees", target=config.apk.stage)
        signer = config.apk and apk_signer(config)
        for arch, entry in spec["archs"].items():
            for format, file in entry["files"].items():
                print(f"packaging {file}", flush=True)
                if format == "tar":
                    package.build(format, arch, spec, tree[arch], staging)
                elif format == "apk":
                    build_apk(config, spec, entry, apk_tree[arch], workdir, staging, signer)
                else:
                    build_package(images[format], format, arch, spec_path, tree[arch], staging)


def export_trees(config, trees, target=None):
    """Export the installed files of target, else the last stage, per architecture key."""
    buildx(config, f"type=local,dest={trees},platform-split=true", target=target)
    archs = config.build.archs
    return {arch.deb: platform_tree(trees, arch, archs) for arch in archs}


def apk_signer(config):
    signer = apk.signer_from_env(config.origin)
    if signer is None:
        print(f"warning: {apk.KEY_ENV} is unset: apks are unsigned", file=sys.stderr)
    return signer


def build_apk(config, spec, entry, tree, workdir, staging, signer):
    """Write one .apk on the host; Alpine has no glibc, so glibc-linked binaries are refused."""
    installed_paths(tree)
    glibc = apk.glibc_binaries(tree)
    if glibc:
        where = f"[apk] stage = {config.apk.stage!r}" if config.apk.stage else "the Dockerfile's last stage"
        raise RuntimeError(
            f"{where} has glibc binaries, which do not run on Alpine: {', '.join(glibc)}\n"
            "  build them against musl or statically in a stage holding only the installed files, "
            "and set [apk] stage"
        )
    with tempfile.TemporaryDirectory(prefix="yesb-apk-", dir=workdir) as directory:
        apk.build(spec, entry, tree, Path(directory), staging, signer)


def sign_built_rpms(config, staging):
    """Sign built RPMs with GPG_KEY_ID, dated at the release time so rebuilds are identical."""
    rpms = [staging / artifact.file for artifact in config.built() if artifact.format == "rpm"]
    if not rpms:
        return
    signer = signer_from_env(release_time(config.root))
    if signer is None:
        print("warning: GPG_KEY_ID is unset: RPMs are unsigned", file=sys.stderr)
        return
    sign_rpms(config.helper_images.rpm, rpms, signer)


def build(config):
    """Build used packages and copy declared artifacts into the output directory."""
    built = config.built()
    files = [artifact.file for artifact in built]
    files += [artifact.file for artifact in config.artifacts.values() if artifact.source is not None]
    script = config.artifacts.get(INSTALL_SCRIPT)
    if not files and not script:
        raise RuntimeError("nothing to build: add [deb], [rpm], [apk], [archive], [appimage], or [artifacts.<name>]")

    output_dir = config.build.output_dir
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{output_dir.name}-build-", dir=output_dir.parent))
    try:
        if built:
            run_packager(config, staging)
            sign_built_rpms(config, staging)
        copy_declared_artifacts(config, staging)
        if script:
            (staging / script.file).write_text(install.script(config))
            (staging / script.file).chmod(0o755)
            files.append(script.file)
        missing = [name for name in files if not (staging / name).is_file()]
        if missing:
            raise RuntimeError(f"build did not produce: {', '.join(missing)}")
        git = config.aur and config.aur.package("git")
        if git:
            shutil.copy2(git.recipe, staging / git.recipe.name)
        write_checksums(staging, files)
        replace_output(staging, output_dir)
    finally:
        if staging.exists():
            shutil.rmtree(staging)

    files = sorted(path for path in output_dir.iterdir() if path.is_file())
    width = max(len(path.name) for path in files)
    print(f"{output_dir.relative_to(config.root) if output_dir.is_relative_to(config.root) else output_dir}/")
    for path in files:
        print(f"  {path.name:<{width}}  {size(path.stat().st_size):>5}")
