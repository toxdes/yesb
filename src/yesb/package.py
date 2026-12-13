"""Write deb, rpm, and tar packages from a tree of files laid out as installed.

`yesb build` runs deb and rpm in the helper images and tar on the host:

    python3 -m yesb.package FORMAT ARCH SPEC TREE OUTPUT

Uses only the standard library.
"""

import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path


def compress_manuals(root):
    """Gzip man and info pages in place, without names or timestamps; links follow their targets."""
    for directory in ("usr/share/man", "usr/share/info"):
        for path in sorted((root / directory).rglob("*")):
            if path.suffix == ".gz":
                continue
            compressed = path.with_name(path.name + ".gz")
            if path.is_symlink():
                compressed.symlink_to(os.readlink(path) + ".gz")
                path.unlink()
            elif path.is_file():
                compressed.write_bytes(gzip.compress(path.read_bytes(), 9, mtime=0))
                path.unlink()


def stage(tree, root):
    shutil.copytree(tree, root, symlinks=True)
    compress_manuals(root)


def normalize(root, epoch):
    """Give every path below root the release time, and directories mode 0755, for reproducible packages."""
    for path in [root, *root.rglob("*")]:
        if path.is_dir() and not path.is_symlink():
            path.chmod(0o755)
        os.utime(path, (epoch, epoch), follow_symlinks=False)


def entries(root):
    """Absolute package paths of the files and links below root."""
    return sorted("/" + str(path.relative_to(root)) for path in root.rglob("*") if path.is_symlink() or path.is_file())


def regular_files(root):
    return [path for path in entries(root) if not (root / path.lstrip("/")).is_symlink()]


def build_deb(spec, arch, tree, workdir, output):
    deb, epoch = spec["deb"], spec["source_date_epoch"]
    pkg = workdir / "deb"
    stage(tree, pkg)
    # Debian keeps the license in the copyright file, not /usr/share/licenses.
    licenses = pkg / "usr/share/licenses"
    if licenses.exists():
        shutil.rmtree(licenses)
        for parent in (licenses.parent, licenses.parent.parent):
            if not any(parent.iterdir()):
                parent.rmdir()
    doc = pkg / "usr/share/doc" / deb["package_name"]
    doc.mkdir(parents=True, exist_ok=True)
    (doc / "copyright").write_text(deb["copyright"])
    (doc / "changelog.gz").write_bytes(gzip.compress(deb["changelog"].encode(), 9, mtime=0))
    control = pkg / "DEBIAN"
    control.mkdir()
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
    (control / "control").write_text("\n".join(fields))
    files = [path for path in regular_files(pkg) if not path.startswith("/DEBIAN/")]
    md5sums = [f"{hashlib.md5((pkg / path.lstrip('/')).read_bytes()).hexdigest()}  {path.lstrip('/')}\n" for path in files]
    (control / "md5sums").write_text("".join(md5sums))
    conffiles = [path for path in files if path.startswith("/etc/")]
    if conffiles:
        (control / "conffiles").write_text("".join(f"{path}\n" for path in conffiles))
    for name, text in deb["scripts"].items():
        script = control / name
        script.write_text(text)
        script.chmod(0o755)
    normalize(pkg, epoch)
    destination = output / arch["files"]["deb"]
    subprocess.run(["dpkg-deb", "--root-owner-group", "--build", str(pkg), str(destination)], check=True)


def rpm_path(path):
    """Quote a path for %files; '%' would start a macro."""
    return '"' + path.replace("%", "%%") + '"'


def rpm_file(path):
    """A %files line; configuration, licenses, and documentation are marked by location."""
    markers = {"/etc/": "%config(noreplace) ", "/usr/share/licenses/": "%license ", "/usr/share/doc/": "%doc "}
    for prefix, marker in markers.items():
        if path.startswith(prefix):
            return marker + rpm_path(path)
    return rpm_path(path)


def owned_directories(root, names):
    """Directories the package owns: those named after it, such as /usr/share/myapp, and empty ones."""
    owned = []
    for path in sorted(root.rglob("*")):
        if path.is_dir() and not path.is_symlink():
            relative = path.relative_to(root)
            if names & set(relative.parts) or not any(path.iterdir()):
                owned.append("/" + str(relative))
    return owned


REPRODUCIBLE_RPM = [
    f"--define={macro}"
    for macro in (
        "dist %{nil}",
        "_buildhost reproducible",
        "use_source_date_epoch_as_buildtime 1",
        "clamp_mtime_to_source_date_epoch 1",
        # Package the tree as given: no stripping, shebang rewriting, or debug packages.
        "__os_install_post %{nil}",
        "debug_package %{nil}",
        # xz, not Fedora's zstd default: rpm 4.11 (CentOS 7, Amazon Linux 2) cannot unpack zstd.
        "_binary_payload w9.xzdio",
    )
]


# Symbol versions other than glibc's differ between distributions: Debian's libcurl has
# CURL_OPENSSL_4, Fedora's has none. Keep libfoo.so.N() and GLIBC_*, drop the rest.
PORTABLE_REQUIRES = "%global __requires_exclude ^[^(]+[.]so[^(]*[(](G[^L]|GL[^I]|GLI[^B]|GLIB[^C]|GLIBC[^_]|[^G)])[^)]*[)]"


def build_rpm(spec, arch, tree, workdir, output):
    rpm = spec["rpm"]
    for directory in ("BUILD", "RPMS", "SOURCES", "SPECS", "SRPMS"):
        (workdir / directory).mkdir()
    staged = workdir / "STAGE"
    stage(tree, staged)
    normalize(staged, spec["source_date_epoch"])
    files = [f"%dir {rpm_path(path)}" for path in owned_directories(staged, {rpm["package_name"], spec["id"]})]
    files += [rpm_file(path) for path in entries(staged)]
    relations = "\n".join(f"{tag}: {value}" for tag, values in rpm["relations"].items() for value in values)
    newline = "\n"
    spec_text = f"""{PORTABLE_REQUIRES}
Name:           {rpm["package_name"]}
Version:        {spec["package_version"]}
Release:        {rpm["release"]}%{{?dist}}
Summary:        {spec["description"]}
License:        {spec["license"]}
{f"URL:            {rpm['url']}" if rpm["url"] else ""}
{relations}

%description
{(spec["long_description"] or spec["description"]).replace("%", "%%")}

%install
cp -a {staged}/. %{{buildroot}}/

%files
%defattr(-,root,root,-)
{newline.join(files)}

{rpm["scriptlets"]}

%changelog
{rpm["changelog"]}"""
    spec_path = workdir / "SPECS" / f"{rpm['package_name']}.spec"
    spec_path.write_text(spec_text)
    defines = ["--define", f"_topdir {workdir}", "--define", f"_tmppath {workdir}"]
    subprocess.run(
        ["rpmbuild", "-bb", "--target", arch["rpm"], *REPRODUCIBLE_RPM, *defines, str(spec_path)],
        check=True,
        stdout=sys.stderr,
    )
    built = f"{rpm['package_name']}-{spec['package_version']}-{rpm['release']}.{arch['rpm']}.rpm"
    shutil.copy2(workdir / "RPMS" / arch["rpm"] / built, output / arch["files"]["rpm"])


def build_tar(spec, arch, tree, workdir, output):
    epoch = spec["source_date_epoch"]
    root = workdir / "tar"
    stage(tree, root)
    normalize(root, epoch)
    destination = output / arch["files"]["tar"]
    with destination.open("wb") as file, gzip.GzipFile("", "wb", 9, file, mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.GNU_FORMAT) as archive:
            for path in [root, *sorted(root.rglob("*"))]:
                name = "./" + str(path.relative_to(root)) if path != root else "."
                info = archive.gettarinfo(path, name)
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                info.mtime = epoch
                if info.isreg():
                    with path.open("rb") as content:
                        archive.addfile(info, content)
                else:
                    archive.addfile(info)


BUILDERS = {"deb": build_deb, "rpm": build_rpm, "tar": build_tar}


def build(format, arch, spec, tree, output):
    """Write the format's package for arch, an architecture key of spec["archs"], to output."""
    with tempfile.TemporaryDirectory(prefix=f"yesb-{format}-") as workdir:
        BUILDERS[format](spec, spec["archs"][arch], Path(tree), Path(workdir), Path(output))


if __name__ == "__main__":
    format, arch, spec, tree, output = sys.argv[1:]
    spec = json.loads(Path(spec).read_text())
    os.environ["SOURCE_DATE_EPOCH"] = str(spec["source_date_epoch"])
    build(format, arch, spec, tree, output)
