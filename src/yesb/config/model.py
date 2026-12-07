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


def package_version(version):
    """The deb and rpm Version: 2.3.4-rc1 is 2.3.4~rc1, which sorts before 2.3.4."""
    return version.replace("-", "~")


def pacman_version(version):
    """The AUR pkgver, which forbids "-": 2.3.4-rc1 is 2.3.4rc1, which sorts before 2.3.4."""
    return version.replace("-", "")


def apk_version(version, release):
    """The Alpine pkgver: 2.3.4-rc1 is 2.3.4_rc1-r0, which sorts before 2.3.4-r0."""
    return f"{version.replace('-', '_')}-r{release}"


def release_version(version):
    """The project version a deb or rpm Version came from."""
    return version.replace("~", "-")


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
    long_description: str | None
    license_file: Path | None


@dataclass(frozen=True)
class Build:
    dockerfile: Path
    context: Path
    output_dir: Path
    archs: tuple[Arch, ...]
    args: Mapping[str, str]


LINT_TOOLS = ("lintian", "rpmlint", "namcap")


@dataclass(frozen=True)
class LintOverride:
    """A lint tag accepted for a stated reason."""

    tool: str
    tag: str
    reason: str


@dataclass(frozen=True)
class AppImage:
    """Installed paths the AppImage runs and shows."""

    binary: PurePosixPath
    icon: PurePosixPath | None
    desktop: PurePosixPath | None


@dataclass(frozen=True)
class Package:
    lint_overrides: tuple[LintOverride, ...]
    appimage: AppImage


# release.toml relationship keys and the deb control fields or RPM tags they set.
DEB_RELATIONS = {
    "depends": "Depends",
    "recommends": "Recommends",
    "suggests": "Suggests",
    "conflicts": "Conflicts",
    "breaks": "Breaks",
    "provides": "Provides",
    "replaces": "Replaces",
}
RPM_RELATIONS = {
    "requires": "Requires",
    "recommends": "Recommends",
    "suggests": "Suggests",
    "conflicts": "Conflicts",
    "provides": "Provides",
    "obsoletes": "Obsoletes",
}
DEB_SCRIPTS = ("preinst", "postinst", "prerm", "postrm")
RPM_SCRIPTS = ("pre", "post", "preun", "postun")


@dataclass(frozen=True)
class Deb:
    package_name: str
    relations: Mapping[str, tuple[str, ...]]
    scripts: Mapping[str, Path]
    section: str
    priority: str
    helper_image: str


@dataclass(frozen=True)
class Rpm:
    package_name: str
    release: str
    relations: Mapping[str, tuple[str, ...]]
    scripts: Mapping[str, Path]
    helper_image: str


@dataclass(frozen=True)
class Apk:
    """[apk]: an Alpine package from stage, or the last stage, which must not need glibc."""

    package_name: str
    release: str
    stage: str | None
    depends: tuple[str, ...]


PACKAGE_FORMATS = ("deb", "rpm", "apk")
BUILT_FORMATS = (*PACKAGE_FORMATS, "tar", "appimage")


@dataclass(frozen=True)
class Artifact:
    """A release file. Built packages have a format and arch; declared files may have a source."""

    id: str
    file: str
    source: Path | None = None
    format: str | None = None
    arch: Arch | None = None


@dataclass(frozen=True)
class Direct:
    artifacts: tuple[str, ...]


@dataclass(frozen=True)
class GitHub:
    """[github]: one GitHub release per version, tagged tag, holding artifacts."""

    repository: str
    tag_template: str
    tag: str
    artifacts: tuple[str, ...]

    def tag_for(self, version):
        return self.tag_template.replace("{version}", version)

    def download_url(self, version, file):
        return f"https://github.com/{self.repository}/releases/download/{self.tag_for(version)}/{file}"


@dataclass(frozen=True)
class Downloads:
    """Where recipes download release files from."""

    host: str
    base_url: str
    published: frozenset[str]

    def url(self, artifact):
        return f"{self.base_url}/{artifact.file}"


HISTORY = ("direct", "github")


@dataclass(frozen=True)
class AptHosting:
    """[hosting.apt]: publish an APT repository below prefix.

    history keeps earlier versions installable: "direct" keeps their packages
    in storage, "github" points at the GitHub release. None lists only the
    current version.
    """

    prefix: str
    suite: str
    component: str
    history: str | None


@dataclass(frozen=True)
class RpmHosting:
    """[hosting.rpm]: publish an RPM repository below prefix; history as for AptHosting."""

    prefix: str
    history: str | None


@dataclass(frozen=True)
class ApkHosting:
    """[hosting.apk]: publish an Alpine repository below prefix; history "direct" or None."""

    prefix: str
    history: str | None


@dataclass(frozen=True)
class Hosting:
    """origin and label name the repositories, which several projects may share."""

    public_base_url: str | None
    origin: str
    label: str
    release_prefix: str
    apt: AptHosting | None
    rpm: RpmHosting | None
    apk: ApkHosting | None


_RELATION_OPERATORS = {"provides": "=", "conflicts": "(?:>=|<=|=|>|<)"}


@dataclass(frozen=True)
class AurPackage:
    """[aur.source], [aur.git], or [aur.bin]. Only bin has no recipe: yesb generates it."""

    kind: str
    name: str
    recipe: Path | None
    depends: tuple[str, ...]
    provides: tuple[str, ...] | None
    conflicts: tuple[str, ...] | None


AUR_KINDS = ("source", "git", "bin")


@dataclass(frozen=True)
class Aur:
    """canonical is the package name that -git and -bin stand in for."""

    srcinfo_helper_image: str
    maintainer: str | None
    canonical: str
    packages: tuple[AurPackage, ...]

    def package(self, kind):
        return next((package for package in self.packages if package.kind == kind), None)

    def relationships(self, version, package):
        """Resolve provides and conflicts for one AUR package.

        Defaults point alternatives at the canonical package; the canonical
        package itself declares none.
        """
        alternative = package.name != self.canonical
        defaults = {
            "provides": (f"{self.canonical}={{version}}",) if alternative else (),
            "conflicts": (self.canonical,) if alternative else (),
        }
        configured = {"provides": package.provides, "conflicts": package.conflicts}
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
                if match.group(1) == package.name:
                    raise ValueError(f"{key}: must not name the package itself: {package.name}")
                values.append(value)
            resolved[key] = values
        return resolved


@dataclass(frozen=True)
class HomebrewAsset:
    source: str
    destination: str


# [homebrew.archives] keys: (os, cpu). A universal macOS archive has no cpu.
HOMEBREW_ARCHIVES = {
    "macos": ("macos", None),
    "macos_amd64": ("macos", "intel"),
    "macos_arm64": ("macos", "arm"),
    "linux_amd64": ("linux", "intel"),
    "linux_arm64": ("linux", "arm"),
}


@dataclass(frozen=True)
class HomebrewArchive:
    artifact: Artifact
    os: str
    cpu: str | None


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


AUR_ARCHIVES = tuple(f"tar.{arch.deb}" for arch in Arch)


@dataclass(frozen=True)
class Config:
    root: Path
    project: Project
    build: Build
    package: Package
    deb: Deb | None
    rpm: Rpm | None
    apk: Apk | None
    artifacts: Mapping[str, Artifact]
    direct: Direct | None
    github: GitHub | None
    downloads: Downloads | None
    hosting: Hosting
    aur: Aur | None
    homebrew: Homebrew | None
    docker: Docker | None
    install: bool

    def referenced(self):
        """IDs some destination or recipe uses."""
        ids = set(self.direct.artifacts if self.direct else ())
        ids.update(self.github.artifacts if self.github else ())
        if self.aur and self.aur.package("bin"):
            ids.update(AUR_ARCHIVES)
        if self.homebrew:
            ids.update(archive.artifact.id for archive in self.homebrew.archives)
        return ids

    def built(self):
        """Packages `yesb build` produces: every deb, rpm, and apk, plus used archives and AppImages."""
        referenced = self.referenced()
        return [
            artifact
            for artifact in self.artifacts.values()
            if artifact.format in PACKAGE_FORMATS or (artifact.format and artifact.id in referenced)
        ]

    def output_paths(self, ids):
        """Paths of artifacts in the build output; fail when any is missing."""
        paths = [self.build.output_dir / self.artifacts[artifact_id].file for artifact_id in ids]
        missing = [path.name for path in paths if not path.is_file()]
        if missing:
            raise RuntimeError(f"missing from {self.build.output_dir}: {', '.join(missing)}; run yesb build")
        return paths
