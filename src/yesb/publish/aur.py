"""Publish AUR packages: binary, stable source, and development (-git). Uploads nothing."""

import re
import shlex

from yesb.checksum import compute_hashes
from yesb.config.model import pacman_version
from yesb.helpers.container import run_isolated
from yesb.plan import Change, GitPush, Plan
from yesb.process import check_tools, run

BIN_PKGBUILD_TEMPLATE = """\
# Maintainer: {maintainer}
pkgname={package_name}
pkgver={version}
pkgrel=1
pkgdesc="{description}"
arch=({archs})
url="{url}"
license=('{license}')
depends=({depends})
provides=({provides})
conflicts=({conflicts})

{sources}
package() {{
  bsdtar -xf "${{srcdir}}/{project_id}-${{pkgver}}.tar.gz" -C "${{pkgdir}}"
}}
"""


def generate_srcinfo(repo, helper_image=None):
    """Generate AUR metadata in its pinned Arch helper."""
    if helper_image is None:
        raise RuntimeError("helper_images.aur: required")
    result = run_isolated(
        helper_image,
        ["sh", "-c", "cp -- /input/PKGBUILD /work/PKGBUILD && makepkg --printsrcinfo"],
        {repo: "/input"},
    )
    if result.returncode:
        detail = result.stderr.strip() or "no diagnostic output"
        raise RuntimeError(f"AUR srcinfo helper failed ({helper_image}): {detail}")
    if not result.stdout.strip():
        raise RuntimeError("makepkg produced an empty .SRCINFO")
    return result.stdout.rstrip("\n") + "\n"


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


def release_archives(config, owner):
    """Return {CARCH: (url, sha256)} for each architecture the project builds."""
    built = [artifact for artifact in config.built() if artifact.package == owner.name and artifact.format == "tar"]
    paths = config.output_paths(artifact.id for artifact in built)
    source = owner.aur.package("bin").download_from
    return {
        artifact.arch.rpm: (config.download_url(source, artifact), compute_hashes(path)[2])
        for artifact, path in zip(built, paths, strict=True)
    }


HOST = "aur.archlinux.org"


def recipe(config, package):
    """Render a project-owned PKGBUILD with this release's static pkgver."""
    template = package.recipe
    pkgbuild = template.read_text()
    if package.kind == "source" and re.search(r"^\s*(?:function\s+)?pkgver\s*(?:\(\s*\))?\s*\{", pkgbuild, re.MULTILINE):
        raise RuntimeError(f"{template}: stable source recipes must not define pkgver()")
    pkgbuild, replacements = re.subn(
        r"^\s*pkgver\s*=.*$", f"pkgver={pacman_version(config.project.version)}", pkgbuild, count=1, flags=re.MULTILINE
    )
    pkgbuild = re.sub(r"^\s*_version\s*=.*$", f"_version={config.project.version}", pkgbuild, count=1, flags=re.MULTILINE)
    if replacements != 1:
        raise RuntimeError(f"{template} must contain one static pkgver assignment")
    return pkgbuild


def binary_recipe(config, owner, archives):
    aur, project = owner.aur, config.project
    package = aur.package("bin")
    relationships = aur.relationships(pacman_version(project.version), package)
    arrays = {key: " ".join(shlex.quote(value) for value in values) for key, values in relationships.items()}
    if package.provides is None and package.name != aur.canonical:
        arrays["provides"] = f'"{aur.canonical}=${{pkgver}}"'
    return BIN_PKGBUILD_TEMPLATE.format(
        maintainer=aur.maintainer,
        package_name=package.name,
        version=pacman_version(project.version),
        description=owner.description or project.name,
        url=project.homepage or project.repository or "",
        license=project.license or "custom",
        project_id=owner.name,
        depends=" ".join(f"'{dependency}'" for dependency in package.depends),
        **arrays,
        archs=" ".join(f"'{arch}'" for arch in archives),
        sources="\n".join(
            f'source_{arch}=("{owner.name}-${{pkgver}}.tar.gz::{url}")\nsha256sums_{arch}=(\'{sha256}\')\n'
            for arch, (url, sha256) in archives.items()
        ),
    )


def package_update(context, aur, package, pkgbuild):
    """Plan one AUR repository update: clone it, render .SRCINFO, compare."""
    config = context.config
    package_name = package.name
    version = pacman_version(config.project.version)
    checkout = context.workdir / package_name
    run(["git", "clone", "--quiet", "--", f"aur@{HOST}:{package_name}.git", str(checkout)])
    staged = context.workdir / f"{package_name}.staged"
    staged.mkdir()
    pkgbuild = pkgbuild.rstrip("\n") + "\n"
    (staged / "PKGBUILD").write_text(pkgbuild)
    srcinfo = generate_srcinfo(staged, config.helper_images.aur)
    validate_relationships(srcinfo, package_name, aur.relationships(version, package))

    files = {"PKGBUILD": pkgbuild, ".SRCINFO": srcinfo}
    current = {name: (checkout / name).read_text() if (checkout / name).exists() else None for name in files}
    if all(content is None for content in current.values()):
        change, label = Change.ADD, f"{package_name} {version}"
    else:
        same = all((current[name] or "").rstrip() == content.rstrip() for name, content in files.items())
        change = Change.KEEP if same else Change.CHANGE
        old = re.search(r"^\s*pkgver = (\S+)", current[".SRCINFO"] or "", re.MULTILINE)
        label = f"{package_name} {version}" if same else f"{package_name} {old.group(1) if old else '(none)'} -> {version}"
    return GitPush(label, checkout, "master", files, f"Release {version}", change, author=aur.maintainer)


def lock_key(config):
    return None


def plan(context):
    config = context.config
    owners = config.having("aur")
    for owner in owners:
        if not owner.aur.maintainer:
            raise RuntimeError(f"packages.{owner.name}.aur.maintainer: required (defaults to project.maintainer)")
    check_tools("git", "ssh", "docker")
    result = Plan("aur")
    for owner in owners:
        result.actions += [package_update(context, owner.aur, package, pkgbuild) for package, pkgbuild in recipes(config, owner)]
    return result


def recipes(config, owner):
    """Return (AUR package, PKGBUILD) for every AUR package of owner."""
    return [
        (package, binary_recipe(config, owner, release_archives(config, owner)) if package.kind == "bin" else recipe(config, package))
        for package in owner.aur.packages
    ]
