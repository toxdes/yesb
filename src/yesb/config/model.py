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
    maintainer: str | None
    homepage: str | None
    repository: str | None
    license: str | None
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
    """The Dockerfile stage that builds the AppImage, and the installed paths it runs and shows."""

    stage: str
    binary: PurePosixPath
    icon: PurePosixPath | None
    desktop: PurePosixPath | None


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


HISTORY = ("bucket", "github")


@dataclass(frozen=True)
class AptRepository:
    """[deb.repository]: an APT repository in the bucket below prefix.

    history keeps earlier versions installable: "bucket" keeps their packages
    beside the latest, "github" redirects to their GitHub release. None lists
    only the latest version.
    """

    prefix: str
    suite: str
    component: str
    history: str | None


@dataclass(frozen=True)
class RpmRepository:
    """[rpm.repository]: an RPM repository in the bucket below prefix; history as for AptRepository."""

    prefix: str
    history: str | None


@dataclass(frozen=True)
class ApkRepository:
    """[apk.repository]: an Alpine repository in the bucket below prefix; history "bucket" or None."""

    prefix: str
    history: str | None


@dataclass(frozen=True)
class Deb:
    relations: Mapping[str, tuple[str, ...]]
    scripts: Mapping[str, Path]
    section: str
    priority: str


@dataclass(frozen=True)
class Rpm:
    release: str
    relations: Mapping[str, tuple[str, ...]]
    scripts: Mapping[str, Path]


@dataclass(frozen=True)
class Apk:
    """An Alpine package from stage, else the package's stage, which must not need glibc."""

    release: str
    stage: str | None
    depends: tuple[str, ...]


@dataclass(frozen=True)
class HelperImages:
    """[helper_images]: the images distro tools run in. None where this yesb names none."""

    apt: str | None
    rpm: str | None
    aur: str | None


PACKAGE_FORMATS = ("deb", "rpm", "apk")
# release.toml sections that build one file per platform, and the format each builds.
PLATFORM_SECTIONS = {"deb": "deb", "rpm": "rpm", "apk": "apk", "archive": "tar", "appimage": "appimage"}
BUILT_FORMATS = tuple(PLATFORM_SECTIONS.values())
INSTALL_SCRIPT = "install_script"


@dataclass(frozen=True)
class Artifact:
    """A release file. Built packages have a format and arch; declared files may have a source."""

    id: str
    file: str
    source: Path | None = None
    format: str | None = None
    arch: Arch | None = None
    package: str | None = None


@dataclass(frozen=True)
class Bucket:
    """[bucket]: object storage served at url. artifacts go below prefix; repositories sit beside them.

    origin and label name the repositories, which several projects may share.
    """

    url: str
    origin: str
    label: str
    prefix: str
    artifacts: tuple[str, ...]

    name = "bucket"

    def download_url(self, version, file):
        return f"{self.url.rstrip('/')}/{self.prefix}/{file}"


@dataclass(frozen=True)
class GitHub:
    """[github]: one GitHub release per version, tagged tag, holding artifacts."""

    name = "github"

    repository: str
    tag_template: str
    tag: str
    artifacts: tuple[str, ...]

    def tag_for(self, version):
        return self.tag_template.replace("{version}", version)

    def download_url(self, version, file):
        return f"https://github.com/{self.repository}/releases/download/{self.tag_for(version)}/{file}"


@dataclass(frozen=True)
class InstallScript:
    """[install_script]: the curl | sh installer. download_from, bucket or github, serves the archive fallback."""

    download_from: str | None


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
    download_from: str | None = None


AUR_KINDS = ("source", "git", "bin")


@dataclass(frozen=True)
class Aur:
    """canonical is the package name that -git and -bin stand in for."""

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
    download_from: str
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


# Repository targets and the package format each serves.
REPOSITORY_FORMATS = {"apt": "deb", "rpm": "rpm", "apk": "apk"}


@dataclass(frozen=True)
class Package:
    """[packages.<name>]: one installable package, its files from a Dockerfile stage."""

    name: str
    description: str | None
    long_description: str | None
    stage: str
    deb: Deb | None
    rpm: Rpm | None
    apk: Apk | None
    archive: bool
    appimage: AppImage | None
    aur: Aur | None
    homebrew: Homebrew | None
    install_script: InstallScript | None

    def section(self, name):
        """The deb, rpm, or apk section, by format name."""
        return {"deb": self.deb, "rpm": self.rpm, "apk": self.apk}[name]


@dataclass(frozen=True)
class Config:
    root: Path
    project: Project
    build: Build
    packages: Mapping[str, Package]
    repositories: Mapping[str, AptRepository | RpmRepository | ApkRepository]
    lint_overrides: tuple[LintOverride, ...]
    artifacts: Mapping[str, Artifact]
    bucket: Bucket | None
    github: GitHub | None
    helper_images: HelperImages
    docker: Docker | None

    def having(self, attribute):
        """Packages that declare a section, such as "deb" or "aur", in file order."""
        return [package for package in self.packages.values() if getattr(package, attribute)]

    def repository_packages(self, target):
        """Packages a repository target serves: those with its format."""
        return self.having(REPOSITORY_FORMATS[target])

    @property
    def origin(self):
        """The repository and signing key name: [bucket] origin, else the project ID."""
        return self.bucket.origin if self.bucket else self.project.id

    def store(self, name):
        """[bucket] or [github], by the name a from or history value uses."""
        return {"bucket": self.bucket, "github": self.github}[name]

    def download_url(self, store, artifact):
        """Where users download artifact from the store a from value names."""
        return self.store(store).download_url(self.project.version, artifact.file)

    def built(self):
        """Files `yesb build` packages: one per declared format and platform."""
        return [artifact for artifact in self.artifacts.values() if artifact.format in BUILT_FORMATS]

    def output_paths(self, ids):
        """Paths of artifacts in the build output; fail when any is missing."""
        artifacts = [self.artifacts[artifact_id] for artifact_id in ids]
        paths = [self.build.output_dir / artifact.file for artifact in artifacts]
        missing = [artifact for artifact, path in zip(artifacts, paths) if not path.is_file()]
        built = [artifact.file for artifact in missing if artifact.format or artifact.source]
        placed = [artifact.file for artifact in missing if not (artifact.format or artifact.source)]
        hints = [f"{', '.join(built)}; run yesb build"] if built else []
        if placed:
            hints.append(f"{', '.join(placed)}; yesb build does not make files without a source: copy them there after it")
        if hints:
            raise RuntimeError(f"missing from {self.build.output_dir}: {'; '.join(hints)}")
        return paths
