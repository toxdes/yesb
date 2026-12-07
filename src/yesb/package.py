"""Write the .deb, .rpm, .tar.gz, and AppImage packages listed for one architecture.

Runs inside the project's packaging stage with only the Python standard
library. Reads package-spec.json, written by `yesb build`, from this file's
directory; reads TARGETARCH from the environment; reads the binary and assets
below PACKAGE_ROOT (default /build); writes to OUTPUT_DIR (default /output).
"""

import gzip
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(os.environ.get("PACKAGE_ROOT", "/build"))
OUT = Path(os.environ.get("OUTPUT_DIR", "/output"))
SPEC = Path(__file__).with_name("package-spec.json")


def source(relative):
    path = ROOT / relative
    if not path.is_file():
        raise SystemExit(f"package.py: not found: {path}")
    return path


def install_file(path, target, mode):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)
    target.chmod(mode)


def install_binary(root, spec):
    install_file(source(spec["binary"]), root / "usr/bin" / spec["binary"], 0o755)


def install_assets(root, assets):
    """Install assets below root; return the directories that directory assets own."""
    owned = []
    for asset in assets:
        path = ROOT / asset["source"]
        destination = root / asset["dest"].lstrip("/")
        if not path.is_dir():
            install_file(source(asset["source"]), destination, asset["mode"])
            continue
        destination.mkdir(parents=True, exist_ok=True)
        owned.append(destination)
        for child in sorted(path.rglob("*")):
            target = destination / child.relative_to(path)
            if child.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                owned.append(target)
            else:
                install_file(child, target, asset["mode"])
    return owned


def compress_manuals(root):
    """Gzip man and info pages in place, without names or timestamps."""
    for directory in ("usr/share/man", "usr/share/info"):
        for path in sorted((root / directory).rglob("*")):
            if path.is_file() and path.suffix != ".gz":
                path.with_name(path.name + ".gz").write_bytes(gzip.compress(path.read_bytes(), 9, mtime=0))
                path.unlink()


def stage(root, spec, assets):
    """Install the binary and assets below root; return the directories that directory assets own."""
    install_binary(root, spec)
    owned = install_assets(root, assets)
    compress_manuals(root)
    return owned


def normalize(root, spec):
    """Give every path below root the release time, and directories mode 0755, for reproducible packages."""
    epoch = spec["source_date_epoch"]
    for path in [root, *root.rglob("*")]:
        if path.is_dir() and not path.is_symlink():
            path.chmod(0o755)
        os.utime(path, (epoch, epoch), follow_symlinks=False)


def package_files(root):
    """Absolute package paths of the regular files below root."""
    return sorted("/" + str(path.relative_to(root)) for path in root.rglob("*") if path.is_file())


def is_config(path):
    return path.startswith("/etc/")


def rpm_file(path):
    """A %files line; configuration, licenses, and documentation are marked by location."""
    markers = {"/etc/": "%config(noreplace) ", "/usr/share/licenses/": "%license ", "/usr/share/doc/": "%doc "}
    for prefix, marker in markers.items():
        if path.startswith(prefix):
            return marker + rpm_path(path)
    return rpm_path(path)


def build_deb(spec, arch, pkg):
    deb = spec["deb"]
    stage(pkg, spec, deb["assets"])
    doc = pkg / "usr/share/doc" / deb["package_name"]
    doc.mkdir(parents=True, exist_ok=True)
    (doc / "copyright").write_text(deb["copyright"])
    (doc / "changelog.gz").write_bytes(gzip.compress(deb["changelog"].encode(), 9, mtime=0))
    conffiles = [path for path in package_files(pkg) if is_config(path)]
    (pkg / "DEBIAN").mkdir()
    fields = [
        f"Package: {deb['package_name']}",
        f"Version: {spec['package_version']}",
        f"Architecture: {arch['deb']}",
        f"Maintainer: {spec['maintainer']}",
        f"Section: {deb['section']}",
        f"Priority: {deb['priority']}",
    ]
    fields += [f"{field}: {', '.join(values)}" for field, values in deb["relations"].items()]
    fields += [f"Description: {deb['description']}", ""]
    (pkg / "DEBIAN/control").write_text("\n".join(fields))
    md5sums = [
        f"{hashlib.md5((pkg / path.lstrip('/')).read_bytes()).hexdigest()}  {path.lstrip('/')}\n"
        for path in package_files(pkg)
        if not path.startswith("/DEBIAN/")
    ]
    (pkg / "DEBIAN/md5sums").write_text("".join(md5sums))
    if conffiles:
        (pkg / "DEBIAN/conffiles").write_text("".join(f"{path}\n" for path in conffiles))
    for name, text in deb["scripts"].items():
        script = pkg / "DEBIAN" / name
        script.write_text(text)
        script.chmod(0o755)
    normalize(pkg, spec)
    destination = OUT / arch["files"]["deb"]
    subprocess.run(["dpkg-deb", "--root-owner-group", "--build", str(pkg), str(destination)], check=True)
    print(f"  -> {destination}")


def rpm_path(path):
    """Quote a path for %files; '%' would start a macro."""
    return '"' + path.replace("%", "%%") + '"'


REPRODUCIBLE_RPM = [
    f"--define={macro}"
    for macro in (
        "dist %{nil}",
        "_buildhost reproducible",
        "use_source_date_epoch_as_buildtime 1",
        "clamp_mtime_to_source_date_epoch 1",
    )
]


def build_rpm(spec, arch, topdir):
    rpm = spec["rpm"]
    for directory in ("BUILD", "RPMS", "SOURCES", "SPECS", "SRPMS", "STAGE"):
        (topdir / directory).mkdir()
    staged = topdir / "STAGE"
    owned = stage(staged, spec, rpm["assets"])
    normalize(staged, spec)
    files = [f"%dir {rpm_path('/' + str(path.relative_to(staged)))}" for path in owned]
    files += [rpm_file(path) for path in package_files(staged)]
    relations = "\n".join(f"{tag}: {value}" for tag, values in rpm["relations"].items() for value in values)
    newline = "\n"
    spec_text = f"""Name:           {rpm["package_name"]}
Version:        {spec["package_version"]}
Release:        {rpm["release"]}%{{?dist}}
Summary:        {spec["description"]}
License:        {spec["license"]}
{f"URL:            {rpm['url']}" if rpm["url"] else ""}
BuildArch:      {arch["rpm"]}
{relations}

%description
{(spec["long_description"] or spec["description"]).replace("%", "%%")}

%install
cp -a {staged}/. %{{buildroot}}/

%files
{newline.join(files)}

{rpm["scriptlets"]}

%changelog
{rpm["changelog"]}"""
    spec_path = topdir / "SPECS" / f"{rpm['package_name']}.spec"
    spec_path.write_text(spec_text)
    subprocess.run(
        ["rpmbuild", "-bb", *REPRODUCIBLE_RPM, "--define", f"_topdir {topdir}", str(spec_path)],
        check=True,
    )
    name = arch["files"]["rpm"]
    destination = OUT / name
    built = f"{rpm['package_name']}-{spec['package_version']}-{rpm['release']}.{arch['rpm']}.rpm"
    shutil.copy2(topdir / "RPMS" / arch["rpm"] / built, destination)
    print(f"  -> {destination}")


def build_tar(spec, arch, pkg):
    stage(pkg, spec, spec["tar"]["assets"])
    normalize(pkg, spec)
    destination = OUT / arch["files"]["tar"]
    ownership = ["--owner=0", "--group=0", "--numeric-owner"]
    archive = ["--format=gnu", "--sort=name", "--use-compress-program=gzip -9n", "-cf", str(destination)]
    subprocess.run(["tar", *ownership, *archive, "-C", str(pkg), "."], check=True)
    print(f"  -> {destination}")


# Libraries every desktop Linux system provides; bundling them breaks the host.
SYSTEM_LIBRARIES = (
    "ld-linux",
    "libc.so",
    "libm.so",
    "libpthread",
    "libdl.so",
    "libstdc++.so",
    "libgcc_s.so",
    "libresolv.so",
    "librt.so",
    "libutil.so",
    "libnss_",
    "libnsl",
)

APPRUN = """#!/bin/bash
APPDIR="$(dirname "$(readlink -f "$0")")"
export LD_LIBRARY_PATH="${{APPDIR}}/usr/lib:${{LD_LIBRARY_PATH}}"
export GSETTINGS_SCHEMA_DIR="${{APPDIR}}/usr/share/glib-2.0/schemas"
if [ -n "$WAYLAND_DISPLAY" ]; then
    export GDK_BACKEND=wayland
else
    export GDK_BACKEND=x11
fi
exec "${{APPDIR}}/usr/bin/{binary}" "$@"
"""


def build_appimage(spec, arch, staging):
    appimage = spec["appimage"]
    runtime = Path("/usr/local/share/appimage-runtime")
    if not runtime.exists():
        raise SystemExit("package.py: AppImage requested but /usr/local/share/appimage-runtime is missing")

    appdir = staging / "AppDir"
    schemas_dir = appdir / "usr/share/glib-2.0/schemas"
    for directory in ("usr/lib", "usr/share/glib-2.0/schemas"):
        (appdir / directory).mkdir(parents=True, exist_ok=True)
    install_binary(appdir, spec)
    if appimage["icon"]:
        icon = source(appimage["icon"])
        shutil.copy2(icon, appdir / icon.name)
        shutil.copy2(icon, appdir / ".DirIcon")
    if appimage["desktop"]:
        desktop = source(appimage["desktop"])
        shutil.copy2(desktop, appdir / desktop.name)

    linked = subprocess.run(["ldd", str(source(spec["binary"]))], capture_output=True, text=True, check=True)
    for line in linked.stdout.splitlines():
        parts = line.split()
        if "=>" not in parts:
            continue
        library = Path(parts[parts.index("=>") + 1])
        if library.is_absolute() and library.exists() and not library.name.startswith(SYSTEM_LIBRARIES):
            shutil.copy2(library, appdir / "usr/lib")

    schemas = Path("/usr/share/glib-2.0/schemas")
    if schemas.exists():
        for schema in schemas.glob("org.gtk*"):
            shutil.copy2(schema, schemas_dir)
        if (schemas / "gschemas.compiled").exists():
            shutil.copy2(schemas / "gschemas.compiled", schemas_dir)
    subprocess.run(["glib-compile-schemas", str(schemas_dir)], check=False)

    apprun = appdir / "AppRun"
    apprun.write_text(APPRUN.format(binary=spec["binary"]))
    apprun.chmod(0o755)

    squashed = staging / f"{spec['id']}.squashfs"
    subprocess.run(["mksquashfs", str(appdir), str(squashed), "-noappend"], check=True)
    destination = OUT / arch["files"]["appimage"]
    with destination.open("wb") as output:
        output.write(runtime.read_bytes())
        output.write(squashed.read_bytes())
    destination.chmod(0o755)
    print(f"  -> {destination}")


def main():
    spec = json.loads(SPEC.read_text())
    os.environ["SOURCE_DATE_EPOCH"] = str(spec["source_date_epoch"])
    target = os.environ.get("TARGETARCH", "amd64")
    arch = spec["archs"].get(target, {"files": {}})
    OUT.mkdir(parents=True, exist_ok=True)
    builders = {"deb": build_deb, "rpm": build_rpm, "tar": build_tar, "appimage": build_appimage}
    for kind in arch["files"]:
        with tempfile.TemporaryDirectory(prefix="yesb-package-") as staging:
            builders[kind](spec, arch, Path(staging))
    print("Done.")


if __name__ == "__main__":
    main()
