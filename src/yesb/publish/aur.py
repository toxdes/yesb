"""Publish AUR packages: binary, stable source, and development (-git)."""

import re
import shlex
import subprocess
import tempfile
from pathlib import Path

from yesb.checksum import compute_hashes
from yesb.config import Arch
from yesb.helpers.container import bind_mount, host_identity
from yesb.process import check_tools, run
from yesb.storage import Bucket

BIN_PKGBUILD_TEMPLATE = """\
# Maintainer: {maintainer}
pkgname={package_name}
pkgver={version}
pkgrel=1
pkgdesc="{description}"
arch=('x86_64' 'aarch64')
url="{url}"
license=('{license}')
depends=({depends})
provides=({provides})
conflicts=({conflicts})

source_x86_64=("{project_id}-${{pkgver}}-x86_64.tar.gz::{release_url}/{project_id}_${{pkgver}}_amd64.tar.gz")
sha256sums_x86_64=('{sha256_amd64}')

source_aarch64=("{project_id}-${{pkgver}}-aarch64.tar.gz::{release_url}/{project_id}_${{pkgver}}_arm64.tar.gz")
sha256sums_aarch64=('{sha256_arm64}')

package() {{
  bsdtar -xf "${{srcdir}}/{project_id}-${{pkgver}}-${{CARCH}}.tar.gz" -C "${{pkgdir}}"
}}
"""


def generate_srcinfo(repo, helper_image=None):
    """Generate AUR metadata in its pinned Arch helper."""
    if helper_image is None:
        raise RuntimeError("Configure [aur].srcinfo_helper_image; host makepkg is not used")
    uid, gid = host_identity()
    command = [
        "docker",
        "run",
        "--rm",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user",
        f"{uid}:{gid}",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=64m",
        "--tmpfs",
        f"/work:rw,noexec,nosuid,size=64m,uid={uid},gid={gid}",
        "--mount",
        bind_mount(repo, "/input", True),
        "--workdir",
        "/work",
        "--env",
        "HOME=/tmp",
        helper_image,
        "sh",
        "-c",
        "cp -- /input/PKGBUILD /work/PKGBUILD && makepkg --printsrcinfo",
    ]
    print("  $ " + " ".join(str(part) for part in command))
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        detail = result.stderr.strip() or "no diagnostic output"
        raise RuntimeError(
            f"AUR srcinfo helper failed ({helper_image}): {detail}"
        )
    if not result.stdout.strip():
        raise RuntimeError("makepkg produced an empty .SRCINFO")
    return result.stdout.rstrip("\n") + "\n"


def clone_or_pull(repo_name, workdir, aur_host, aur_user):
    repo_path = workdir / repo_name
    aur_url = f"{aur_user}@{aur_host}:{repo_name}.git"

    if (repo_path / ".git").exists():
        run(["git", "-C", str(repo_path), "pull", "--rebase"], cwd=workdir)
    else:
        run(["git", "clone", "--", aur_url, str(repo_path)], cwd=workdir)
    return repo_path


def validate_relationships(srcinfo, package_name, required):
    """Check makepkg's evaluated metadata, including per-package overrides."""
    base = {key: [] for key in required}
    packages = {}
    section = base
    for line in srcinfo.splitlines():
        key, separator, value = line.strip().partition("=")
        if not separator or key.lstrip().startswith("#"):
            continue
        key, value = key.strip(), value.strip()
        if key == "pkgname":
            section = packages.setdefault(value, {})
        elif key in required:
            section.setdefault(key, []).append(value)
    if package_name not in packages:
        raise RuntimeError(f"AUR metadata does not declare package {package_name}")
    for key, expected in required.items():
        actual = packages[package_name].get(key, base[key])
        for value in actual:
            if re.split(r"[<>=]", value, maxsplit=1)[0] == package_name:
                raise RuntimeError(f"AUR {package_name}: {key} must not name the package itself")
        missing = set(expected) - set(actual)
        if missing:
            raise RuntimeError(
                f"AUR {package_name}: PKGBUILD is missing {key}: {', '.join(sorted(missing))}; "
                "update the project-owned PKGBUILD"
            )


def push_aur(
    repo_name,
    pkgbuild_text,
    *,
    aur_host,
    aur_user,
    maintainer,
    version,
    srcinfo_helper_image=None,
    relationships=None,
):
    with tempfile.TemporaryDirectory(prefix="aur-") as tmp:
        workdir = Path(tmp)
        repo = clone_or_pull(repo_name, workdir, aur_host, aur_user)

        old_pkg = (
            (repo / "PKGBUILD").read_text() if (repo / "PKGBUILD").exists() else ""
        )
        old_src = (
            (repo / ".SRCINFO").read_text() if (repo / ".SRCINFO").exists() else ""
        )

        pkgbuild_text = pkgbuild_text.rstrip("\n") + "\n"
        (repo / "PKGBUILD").write_text(pkgbuild_text)
        srcinfo = generate_srcinfo(repo, srcinfo_helper_image)
        if relationships is not None:
            validate_relationships(srcinfo, repo_name, relationships)

        if (
            old_pkg.rstrip() == pkgbuild_text.rstrip()
            and old_src.rstrip() == srcinfo.rstrip()
        ):
            print(f"  -> AUR {repo_name}: no changes, skipping")
            return

        (repo / ".SRCINFO").write_text(srcinfo)

        run(["git", "-C", str(repo), "add", "PKGBUILD", ".SRCINFO"])
        run(
            [
                "git",
                "-C",
                str(repo),
                "commit",
                "--author",
                maintainer,
                "-m",
                f"Release {version}",
            ]
        )
        run(["git", "-C", str(repo), "push", "-u", "origin", "HEAD:master"])


def release_archives(config):
    """Return {CARCH: (path, sha256)} for both architectures the recipe declares."""
    archives = {}
    missing = []
    for arch in Arch:
        tarball = config.build.output_dir / config.package_files(arch).archive
        if tarball.is_file():
            archives[arch.rpm] = (tarball, compute_hashes(tarball)[2])
        else:
            missing.append(tarball.name)
    if missing:
        raise RuntimeError(f"missing release archive(s): {', '.join(missing)}")
    return archives


def recipe(config, kind):
    """Render a project-owned PKGBUILD with this release's static pkgver."""
    template = config.aur.source_pkgbuild if kind == "source" else config.aur.git_pkgbuild
    pkgbuild = template.read_text()
    if kind == "source" and re.search(r"^\s*(?:function\s+)?pkgver\s*(?:\(\s*\))?\s*\{", pkgbuild, re.MULTILINE):
        raise RuntimeError(f"{template}: stable source recipes must not define pkgver()")
    pkgbuild, replacements = re.subn(
        r"^\s*pkgver\s*=.*$", f"pkgver={config.project.version}", pkgbuild, count=1, flags=re.MULTILINE
    )
    if replacements != 1:
        raise RuntimeError(f"{template} must contain one static pkgver assignment")
    return pkgbuild


def binary_recipe(config, archives, maintainer):
    aur, project, hosting = config.aur, config.project, config.hosting
    package_name = aur.binary_package
    relationships = aur.relationships(project.version, package_name)
    arrays = {key: " ".join(shlex.quote(value) for value in values) for key, values in relationships.items()}
    if aur.provides is None and package_name != aur.package_name:
        arrays["provides"] = f'"{aur.package_name}=${{pkgver}}"'
    return BIN_PKGBUILD_TEMPLATE.format(
        maintainer=maintainer,
        package_name=package_name,
        version=project.version,
        description=project.description or project.name,
        url=project.homepage or project.repository or "",
        license=project.license or "custom",
        project_id=project.id,
        release_url=f"{hosting.public_base_url.rstrip('/')}/{hosting.release_prefix}",
        depends=" ".join(f"'{dependency}'" for dependency in aur.depends),
        **arrays,
        sha256_amd64=archives["x86_64"][1],
        sha256_arm64=archives["aarch64"][1],
    )


def publish(config):
    aur = config.aur
    if aur is None:
        raise RuntimeError("aur: add an [aur] section")
    hosting = config.hosting.aur
    if not hosting.maintainer:
        raise RuntimeError("hosting.aur.maintainer: required (defaults to project.maintainer)")
    check_tools("git", "ssh", "docker")
    version = config.project.version

    def push(package_name, pkgbuild):
        push_aur(
            package_name,
            pkgbuild,
            aur_host=hosting.host,
            aur_user=hosting.ssh_user,
            maintainer=hosting.maintainer,
            version=version,
            srcinfo_helper_image=aur.srcinfo_helper_image,
            relationships=aur.relationships(version, package_name),
        )
        print(f"  -> AUR: {package_name} updated")

    if aur.source_pkgbuild:
        push(aur.package_name, recipe(config, "source"))
    if aur.git_pkgbuild:
        push(aur.git_package, recipe(config, "git"))
    if aur.binary:
        if config.hosting.public_base_url is None:
            raise RuntimeError("hosting.public_base_url: required to publish the binary AUR package")
        archives = release_archives(config)
        bucket = Bucket.from_env()
        print("Uploading release archives ...")
        for tarball, _checksum in archives.values():
            bucket.upload_file(tarball, f"{config.hosting.release_prefix}/{tarball.name}")
        push(aur.binary_package, binary_recipe(config, archives, hosting.maintainer))
