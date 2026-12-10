"""Write an AppImage from the files at /build, laid out as installed.

Runs in the project's `appimage` Dockerfile stage, which has the target's
libraries. Reads appimage-spec.json next to this file and TARGETARCH; writes
/output. Uses only the standard library.
"""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

TREE = Path("/build")
OUT = Path("/output")
RUNTIME = Path("/usr/local/share/appimage-runtime")
SPEC = Path(__file__).with_name("appimage-spec.json")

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
exec "${{APPDIR}}{binary}" "$@"
"""


def installed(path):
    """The file at the package path in /build."""
    source = TREE / path.lstrip("/")
    if not source.is_file():
        raise SystemExit(f"appimage.py: not in /build: {path}")
    return source


def elf_files(root):
    """Every ELF file under root: the binary, its helpers, and plugins it loads at run time."""
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as stream:
                if stream.read(4) == b"\x7fELF":
                    yield path


def linked_libraries(files):
    """The libraries outside /build that the files load, less SYSTEM_LIBRARIES."""
    libraries = set()
    for path in files:
        # ldd fails on static binaries, which load nothing.
        linked = subprocess.run(["ldd", str(path)], capture_output=True, text=True, check=False)
        for line in linked.stdout.splitlines():
            parts = line.split()
            if "=>" not in parts:
                continue
            library = Path(parts[parts.index("=>") + 1])
            if (
                library.is_absolute() and library.exists() and not library.is_relative_to(TREE)
                and not library.name.startswith(SYSTEM_LIBRARIES)
            ):
                libraries.add(library)
    return sorted(libraries)


def build(spec, name, staging):
    appdir = staging / "AppDir"
    shutil.copytree(TREE, appdir, symlinks=True)
    schemas_dir = appdir / "usr/share/glib-2.0/schemas"
    for directory in (appdir / "usr/lib", schemas_dir):
        directory.mkdir(parents=True, exist_ok=True)
    if spec["icon"]:
        icon = installed(spec["icon"])
        shutil.copy2(icon, appdir / icon.name)
        shutil.copy2(icon, appdir / ".DirIcon")
    if spec["desktop"]:
        desktop = installed(spec["desktop"])
        shutil.copy2(desktop, appdir / desktop.name)

    installed(spec["binary"])
    for library in linked_libraries(elf_files(TREE)):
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

    squashed = staging / "AppDir.squashfs"
    subprocess.run(["mksquashfs", str(appdir), str(squashed), "-noappend"], check=True)
    destination = OUT / name
    with destination.open("wb") as output:
        output.write(RUNTIME.read_bytes())
        output.write(squashed.read_bytes())
    destination.chmod(0o755)
    print(f"  -> {destination}")


def main():
    if not RUNTIME.exists():
        raise SystemExit(f"appimage.py: {RUNTIME} is missing")
    spec = json.loads(SPEC.read_text())
    target = os.environ.get("TARGETARCH", "amd64")
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="yesb-appimage-") as staging:
        build(spec, spec["files"][target], Path(staging))


if __name__ == "__main__":
    main()
