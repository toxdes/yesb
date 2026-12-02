"""Typed release.toml model. Values are validated and resolved by parse.py."""

import enum
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


class Arch(enum.Enum):
    """A supported target architecture and its name in each packaging ecosystem."""

    AMD64 = ("linux/amd64", "amd64", "x86_64")
    ARM64 = ("linux/arm64", "arm64", "aarch64")

    def __init__(self, platform, deb, rpm):
        self.platform = platform
        self.deb = deb
        self.rpm = rpm

    @classmethod
    def from_platform(cls, platform):
        for arch in cls:
            if arch.platform == platform:
                return arch
        raise ValueError(platform)


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    version: str
    description: str | None
    maintainer: str | None
    homepage: str | None
    repository: str | None
    license: str | None


@dataclass(frozen=True)
class Build:
    dockerfile: Path
    context: Path
    output_dir: Path
    archs: tuple[Arch, ...]
    args: Mapping[str, str]


@dataclass(frozen=True)
class Asset:
    source: PurePosixPath
    dest: PurePosixPath
    mode: int


@dataclass(frozen=True)
class Package:
    binary: str
    deb_assets: tuple[Asset, ...]
    rpm_assets: tuple[Asset, ...]
    archive_assets: tuple[Asset, ...]
    appimage_icon: PurePosixPath | None
    appimage_desktop: PurePosixPath | None


@dataclass(frozen=True)
class Deb:
    package_name: str
    depends: tuple[str, ...]
    section: str
    priority: str
    helper_image: str | None


@dataclass(frozen=True)
class Rpm:
    package_name: str
    release: str
    requires: tuple[str, ...]
    helper_image: str | None


@dataclass(frozen=True)
class Artifact:
    name: str
    source: Path | None
    platform: str | None
    architecture: str | None


@dataclass(frozen=True)
class AptHosting:
    suite: str
    component: str
    origin: str
    label: str


@dataclass(frozen=True)
class AurHosting:
    host: str
    ssh_user: str
    maintainer: str | None


@dataclass(frozen=True)
class Hosting:
    public_base_url: str | None
    release_prefix: str
    apt_prefix: str
    rpm_prefix: str
    apt: AptHosting
    aur: AurHosting


_RELATION_OPERATORS = {"provides": "=", "conflicts": "(?:>=|<=|=|>|<)"}


@dataclass(frozen=True)
class Aur:
    srcinfo_helper_image: str
    package_name: str
    binary_package: str
    git_package: str
    source_pkgbuild: Path | None
    git_pkgbuild: Path | None
    binary: bool
    depends: tuple[str, ...]
    provides: tuple[str, ...] | None
    conflicts: tuple[str, ...] | None

    def relationships(self, version, package_name):
        """Resolve provides and conflicts for one AUR package.

        Defaults point alternatives at the canonical package; the canonical
        package itself declares none.
        """
        alternative = package_name != self.package_name
        defaults = {
            "provides": (f"{self.package_name}={{version}}",) if alternative else (),
            "conflicts": (self.package_name,) if alternative else (),
        }
        configured = {"provides": self.provides, "conflicts": self.conflicts}
        resolved = {}
        for key, operator in _RELATION_OPERATORS.items():
            pattern = rf"([A-Za-z0-9@_+][A-Za-z0-9@_+.-]*)(?:{operator}[A-Za-z0-9+_.:~\-]+)?"
            values = []
            templates = configured[key] if configured[key] is not None else defaults[key]
            for template in templates:
                value = template.replace("{version}", version)
                match = re.fullmatch(pattern, value)
                if not match:
                    raise ValueError(f"{key}: invalid package relation: {template!r}")
                if match.group(1) == package_name:
                    raise ValueError(f"{key}: must not name the package itself: {package_name}")
                values.append(value)
            resolved[key] = values
        return resolved


@dataclass(frozen=True)
class HomebrewAsset:
    source: str
    destination: str


@dataclass(frozen=True)
class HomebrewArchive:
    artifact: Artifact
    architecture: str
    url: str


@dataclass(frozen=True)
class Homebrew:
    tap: str
    formula: str
    remote: str
    branch: str
    binary: str
    assets: tuple[HomebrewAsset, ...]
    archives: tuple[HomebrewArchive, ...]


@dataclass(frozen=True)
class Docker:
    image: str
    dockerfile: Path
    context: Path
    archs: tuple[Arch, ...]
    target: str | None
    publish_latest: bool
    args: Mapping[str, str]


@dataclass(frozen=True)
class PackageFiles:
    """Filenames package.py writes for one architecture."""

    deb: str
    rpm: str
    archive: str
    appimage: str


@dataclass(frozen=True)
class Config:
    root: Path
    project: Project
    build: Build
    package: Package
    deb: Deb | None
    rpm: Rpm | None
    artifacts: tuple[Artifact, ...]
    hosting: Hosting
    aur: Aur | None
    homebrew: Homebrew | None
    docker: Docker | None

    def package_files(self, arch):
        project, version = self.project, self.project.version
        deb_name = self.deb.package_name if self.deb else project.id
        rpm_name = self.rpm.package_name if self.rpm else project.id
        rpm_release = self.rpm.release if self.rpm else "1"
        return PackageFiles(
            deb=f"{deb_name}_{version}_{arch.deb}.deb",
            rpm=f"{rpm_name}-{version}-{rpm_release}.{arch.rpm}.rpm",
            archive=f"{project.id}_{version}_{arch.deb}.tar.gz",
            appimage=f"{project.id}-{version}-{arch.deb}.AppImage",
        )
