"""Parse release.toml into the typed model, reporting every problem at once."""

import difflib
import re
import tomllib
from pathlib import Path, PurePosixPath

from yesb import __version__
from yesb.config.model import (
    AUR_ARCHIVES,
    BUILT_FORMATS,
    DEB_RELATIONS,
    DEB_SCRIPTS,
    HISTORY,
    HOMEBREW_ARCHIVES,
    LINT_TOOLS,
    RPM_RELATIONS,
    RPM_SCRIPTS,
    Apk,
    ApkHosting,
    AptHosting,
    Arch,
    Artifact,
    AppImage,
    AUR_KINDS,
    Aur,
    AurPackage,
    Build,
    Config,
    Deb,
    Direct,
    Docker,
    Downloads,
    GitHub,
    Homebrew,
    HomebrewArchive,
    HomebrewAsset,
    Hosting,
    LintOverride,
    Package,
    Project,
    Rpm,
    RpmHosting,
    apk_version,
)
from yesb.helpers.images import DEFAULT_IMAGES
from yesb.paths import safe_object_path

ARTIFACT_ID = re.compile(r"[a-z0-9][a-z0-9._-]*")
SAFE_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9+_.-]*")
SAFE_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9+._~]*")
PROJECT_VERSION = re.compile(r"[0-9][A-Za-z0-9+._]*(?:-[A-Za-z][A-Za-z0-9.]*)?")
PINNED_IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+-]*@sha256:[0-9a-f]{64}")
DOCKER_IMAGE = re.compile(r"[a-z0-9](?:[a-z0-9._/-]*[a-z0-9])?")
GITHUB_REPOSITORY = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")
GITHUB_URL = re.compile(r"https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?")
GIT_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
HOMEBREW_INSTALL_METHODS = frozenset(
    {"bin", "sbin", "lib", "libexec", "include", "share", "etc", "var", "doc", "man"}
    | {f"man{number}" for number in range(1, 10)}
)
_DEB_ALTERNATIVE = r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?(?: ?\((?:<<|<=|=|>=|>>) ?[A-Za-z0-9.+~:-]+\))?"
DEB_RELATION = re.compile(rf"{_DEB_ALTERNATIVE}(?: ?\| ?{_DEB_ALTERNATIVE})*")
APK_RELATION = re.compile(r"!?[A-Za-z0-9_][A-Za-z0-9_.+:/-]*(?:(?:<|<=|=|>=|>|~)[A-Za-z0-9._]+(?:-r[0-9]+)?)?")
APK_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+)*[a-z]?(?:_(?:alpha|beta|pre|rc|cvs|svn|git|hg|p)[0-9]*)*-r[0-9]+")
RPM_RELATION = re.compile(r"[A-Za-z0-9_/][A-Za-z0-9_.+()/:-]*(?: (?:<|<=|=|>=|>) [A-Za-z0-9._+~^:-]+)?")
_INVALID = object()
_REQUIRED = object()


class ConfigError(Exception):
    """release.toml is invalid. Each entry of problems is one diagnostic."""

    def __init__(self, path, problems):
        self.path = path
        self.problems = problems
        super().__init__("\n".join(f"{path}: {problem}" for problem in problems))


class _Table:
    """A TOML table that records type errors and rejects keys nobody read."""

    def __init__(self, data, label, problems):
        self.data = data
        self.label = label
        self.problems = problems
        self.read = set()

    def key(self, name):
        return f"{self.label}.{name}" if self.label else name

    def fail(self, name, message):
        self.problems.append(f"{self.key(name)}: {message}")
        return _INVALID

    def has(self, name):
        return name in self.data

    def _get(self, name, kind, description, default):
        self.read.add(name)
        if name not in self.data:
            if default is _REQUIRED:
                return self.fail(name, "required")
            return default
        value = self.data[name]
        if not isinstance(value, kind) or isinstance(value, bool) != (kind is bool):
            return self.fail(name, f"must be {description}")
        return value

    def str(self, name, default=None, *, pattern=None):
        value = self._get(name, str, "a string", default)
        if not isinstance(value, str):
            return value
        if not value.strip():
            return self.fail(name, "must not be empty")
        if pattern is not None and not pattern.fullmatch(value):
            return self.fail(name, "contains unsupported characters")
        return value

    def bool(self, name, default):
        return self._get(name, bool, "true or false", default)

    def int(self, name, default):
        return self._get(name, int, "an integer", default)

    def str_list(self, name, default=()):
        values = self._get(name, list, "an array of strings", default)
        if values is _INVALID or values is default:
            return values
        if any(not isinstance(value, str) or not value.strip() for value in values):
            return self.fail(name, "must contain only non-empty strings")
        return tuple(values)

    def scalars(self, name):
        values = self._get(name, dict, "a table", {})
        if values is _INVALID:
            return values
        if any(not isinstance(value, (str, int, float, bool)) for value in values.values()):
            return self.fail(name, "must contain only scalar values")
        return {key: str(value) for key, value in values.items()}

    def table(self, name):
        """Return a sub-table, or None when absent."""
        value = self._get(name, dict, "a table", None)
        if not isinstance(value, dict):
            return None
        return _Table(value, self.key(name), self.problems)

    def tables(self, name):
        values = self._get(name, list, "an array of tables", [])
        if values is _INVALID:
            return []
        tables = []
        for index, value in enumerate(values):
            label = f"{self.key(name)}[{index}]"
            if not isinstance(value, dict):
                self.problems.append(f"{label}: must be a table")
                continue
            tables.append(_Table(value, label, self.problems))
        return tables

    def close(self):
        """Report keys that no parser consumed."""
        for name in sorted(set(self.data) - self.read):
            hint = difflib.get_close_matches(name, sorted(self.read), n=1)
            suffix = f" (did you mean '{hint[0]}'?)" if hint else ""
            self.problems.append(f"{self.key(name)}: unknown key{suffix}")


class _Parser:
    def __init__(self, root, problems):
        self.root = root
        self.problems = problems

    def path(self, table, name, default, *, kind=None, allow_root=False):
        """Resolve a project-relative path that must stay inside the project."""
        value = table.str(name, default)
        if not isinstance(value, str):
            return value
        raw = Path(value)
        resolved = (self.root / raw).resolve()
        if raw.is_absolute():
            return table.fail(name, "must be relative to the project root")
        if not resolved.is_relative_to(self.root) or (resolved == self.root and not allow_root):
            return table.fail(name, "must stay inside the project root")
        if kind == "file" and not resolved.is_file():
            return table.fail(name, f"not a file: {resolved}")
        if kind == "directory" and not resolved.is_dir():
            return table.fail(name, f"not a directory: {resolved}")
        return resolved

    def relative(self, table, name, default=_REQUIRED):
        """A path below a packaging root, such as /build or an archive."""
        value = table.str(name, default)
        if not isinstance(value, str):
            return value
        path = PurePosixPath(value)
        if path.is_absolute() or ".." in path.parts:
            return table.fail(name, "must be a relative path without '..'")
        return path

    def object_prefix(self, table, name, default):
        value = table.str(name, default)
        if isinstance(value, str):
            try:
                safe_object_path(value)
            except RuntimeError:
                return table.fail(name, "must be a safe object prefix")
        return value

    def archs(self, table, name, default=("linux/amd64",)):
        platforms = table.str_list(name, default)
        if platforms is _INVALID:
            return ()
        archs = []
        for platform in platforms:
            try:
                archs.append(Arch.from_platform(platform))
            except ValueError:
                supported = ", ".join(arch.platform for arch in Arch)
                table.fail(name, f"unsupported platform {platform!r}; supported: {supported}")
        if not archs:
            table.fail(name, "must not be empty")
        elif len(set(archs)) != len(archs):
            table.fail(name, "must not repeat a platform")
        return tuple(archs)

    def helper_image(self, table, name, default=None):
        value = table.str(name, default)
        if isinstance(value, str) and not PINNED_IMAGE.fullmatch(value):
            return table.fail(name, "must be pinned by sha256 digest")
        return value

    def project(self, table):
        project_id = table.str("id", _REQUIRED, pattern=SAFE_IDENTIFIER)
        version_file = self.path(table, "version_file", _REQUIRED, kind="file")
        version = _INVALID
        if isinstance(version_file, Path):
            version = version_file.read_text().strip()
            if re.fullmatch(r"[vV][0-9].*", version):
                version = table.fail("version_file", f"{version!r}: remove the v; [github].tag adds it")
            elif not PROJECT_VERSION.fullmatch(version):
                version = table.fail(
                    "version_file",
                    f"{version!r}: use digits, letters, '.', '+', and one pre-release suffix such as -rc1",
                )
        return Project(
            id=project_id,
            name=table.str("name", project_id),
            version=version,
            description=table.str("description"),
            maintainer=table.str("maintainer"),
            homepage=table.str("homepage"),
            repository=table.str("repository"),
            license=table.str("license"),
            long_description=self.text(table, "long_description"),
            license_file=self.path(table, "license_file", None, kind="file"),
        )

    def text(self, table, name):
        """Optional multi-line prose; tabs and control characters are rejected."""
        value = table.str(name)
        if isinstance(value, str):
            if any(ord(char) < 32 and char != "\n" or ord(char) == 127 for char in value):
                return table.fail(name, "must not contain tabs or control characters")
            return value.strip("\n")
        return value

    def lint_overrides(self, lint):
        if lint is None:
            return ()
        overrides = []
        for entry in lint.tables("overrides"):
            tool = entry.str("tool", _REQUIRED)
            if isinstance(tool, str) and tool not in LINT_TOOLS:
                tool = entry.fail("tool", f"must be one of: {', '.join(LINT_TOOLS)}")
            overrides.append(
                LintOverride(
                    tool=tool,
                    tag=entry.str("tag", _REQUIRED, pattern=re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")),
                    reason=_single_line(entry, "reason", _REQUIRED),
                )
            )
            entry.close()
        lint.close()
        return tuple(overrides)

    def build(self, table):
        return Build(
            dockerfile=self.path(table, "dockerfile", "Dockerfile"),
            context=self.path(table, "context", ".", kind="directory", allow_root=True),
            output_dir=self.path(table, "output_dir", "dist"),
            archs=self.archs(table, "platforms"),
            args=table.scalars("args"),
        )

    def package_path(self, table, name, default):
        """An absolute path inside the package, such as /usr/bin/<app_name>."""
        value = table.str(name, default)
        if isinstance(value, str):
            path = PurePosixPath(value)
            if not path.is_absolute() or ".." in path.parts or path == PurePosixPath("/"):
                return table.fail(name, "must be an absolute package path")
            return path
        return value

    def package(self, top, project_id):
        """[appimage] and [lint]; [package] held both before."""
        old = top.table("package")
        if old is not None:
            for key in old.data:
                old.read.add(key)
                if key in ("appimage", "lint"):
                    old.fail(key, f"moved to [{key}]")
                else:
                    old.fail(key, "removed: install files in the Dockerfile's last stage, at their installed paths")
        appimage = top.table("appimage") or _Table({}, "appimage", self.problems)
        package = Package(
            lint_overrides=self.lint_overrides(top.table("lint")),
            appimage=AppImage(
                binary=self.package_path(appimage, "binary", f"/usr/bin/{project_id}"),
                icon=self.package_path(appimage, "icon", None),
                desktop=self.package_path(appimage, "desktop", None),
            ),
        )
        appimage.close()
        return package

    def relations(self, table, fields, grammar):
        """Map control fields or tags to their declared values."""
        relations = {}
        for key, field in fields.items():
            values = table.str_list(key)
            if not isinstance(values, tuple):
                continue
            for value in values:
                if not grammar.fullmatch(value):
                    table.fail(key, f"invalid package relation: {value!r}")
            if values:
                relations[field] = values
        return relations

    def scripts(self, table, names):
        scripts = table.table("scripts")
        if scripts is None:
            return {}
        paths = {name: self.path(scripts, name, None, kind="file") for name in names if scripts.has(name)}
        scripts.close()
        return paths

    def deb(self, table, project_id):
        return Deb(
            package_name=table.str("package_name", project_id, pattern=SAFE_IDENTIFIER),
            relations=self.relations(table, DEB_RELATIONS, DEB_RELATION),
            scripts=self.scripts(table, DEB_SCRIPTS),
            section=table.str("section", "utils"),
            priority=table.str("priority", "optional"),
            helper_image=self.helper_image(table, "helper_image", DEFAULT_IMAGES["deb"] or _REQUIRED),
        )

    def rpm(self, table, project_id):
        return Rpm(
            package_name=table.str("package_name", project_id, pattern=SAFE_IDENTIFIER),
            release=table.str("release", "1", pattern=SAFE_VERSION),
            relations=self.relations(table, RPM_RELATIONS, RPM_RELATION),
            scripts=self.scripts(table, RPM_SCRIPTS),
            helper_image=self.helper_image(table, "helper_image", DEFAULT_IMAGES["rpm"] or _REQUIRED),
        )

    def apk(self, table, project):
        apk = Apk(
            package_name=table.str("package_name", project.id, pattern=re.compile(r"[a-z0-9][a-z0-9+_.-]*")),
            release=table.str("release", "0", pattern=re.compile(r"[0-9]+")),
            stage=table.str("stage", pattern=SAFE_IDENTIFIER),
            depends=table.str_list("depends"),
        )
        if isinstance(apk.depends, tuple):
            for value in apk.depends:
                if not APK_RELATION.fullmatch(value):
                    table.fail("depends", f"invalid package relation: {value!r}")
        if isinstance(project.version, str) and isinstance(apk.release, str):
            version = apk_version(project.version, apk.release)
            if not APK_VERSION.fullmatch(version):
                self.problems.append(
                    f"apk: version {project.version!r} is {version!r} on Alpine, which apk rejects; "
                    "use numbers and dots with an optional -alpha, -beta, -pre, or -rc suffix"
                )
        return apk

    def artifacts(self, table, project, build, deb, rpm, apk):
        """Built packages under fixed IDs, plus [artifacts.<id>] files."""
        artifacts = {}
        version = project.version
        names = (version, project.id, deb and deb.package_name, rpm and rpm.package_name, rpm and rpm.release,
                 apk and apk.package_name, apk and apk.release)
        if not any(value is _INVALID for value in names):
            for arch in build.archs:
                files = {
                    "deb": deb and f"{deb.package_name}_{version}_{arch.deb}.deb",
                    "rpm": rpm and f"{rpm.package_name}-{version.replace('-', '.')}-{rpm.release}.{arch.rpm}.rpm",
                    "apk": apk and f"{apk.package_name}-{apk_version(version, apk.release)}.{arch.rpm}.apk",
                    "tar": f"{project.id}_{version}_linux_{arch.deb}.tar.gz",
                    "appimage": f"{project.id}-{version}-{arch.rpm}.AppImage",
                }
                for fmt, file in files.items():
                    if file:
                        artifact_id = f"{fmt}.{arch.deb}"
                        artifacts[artifact_id] = Artifact(artifact_id, file, format=fmt, arch=arch)
        if table is None:
            return artifacts
        files = {artifact.file for artifact in artifacts.values()}
        for artifact_id, value in table.data.items():
            table.read.add(artifact_id)
            label = table.key(artifact_id)
            if not isinstance(value, dict):
                self.problems.append(f"{label}: must be a table with file = ...; pattern lists are removed")
                continue
            if not ARTIFACT_ID.fullmatch(artifact_id):
                self.problems.append(f"{label}: ID must be lowercase letters, digits, '.', '_' or '-'")
                continue
            if artifact_id.split(".", 1)[0] in BUILT_FORMATS:
                self.problems.append(f"{label}: IDs starting with {', '.join(BUILT_FORMATS)} are reserved")
                continue
            entry = _Table(value, label, self.problems)
            file = entry.str("file", _REQUIRED)
            if isinstance(file, str):
                file = _render(entry, "file", file, version)
            if isinstance(file, str):
                if PurePosixPath(file).name != file or file in {".", ".."} or "\\" in file:
                    file = entry.fail("file", "must be a filename")
                elif file in files:
                    file = entry.fail("file", "duplicates another artifact")
                files.add(file)
            source = self.path(entry, "source", _REQUIRED) if entry.has("source") else None
            artifacts[artifact_id] = Artifact(artifact_id, file, source=source)
            entry.close()
        return artifacts

    def artifact_ids(self, table):
        ids = table.str_list("artifacts", _REQUIRED)
        if isinstance(ids, tuple) and not ids:
            ids = table.fail("artifacts", "must not be empty")
        if isinstance(ids, tuple) and len(set(ids)) != len(ids):
            ids = table.fail("artifacts", "must not repeat an ID")
        return ids

    def direct(self, table):
        return Direct(artifacts=self.artifact_ids(table))

    def github(self, table, project):
        url = GITHUB_URL.fullmatch(project.repository) if isinstance(project.repository, str) else None
        repository = table.str("repository", url.group(1) if url else _REQUIRED, pattern=GITHUB_REPOSITORY)
        tag = table.str("tag", "v{version}")
        template = tag
        if isinstance(tag, str):
            tag = _render(table, "tag", tag, project.version)
        if isinstance(tag, str) and (not GIT_TAG.fullmatch(tag) or ".." in tag or tag.endswith(".lock")):
            tag = table.fail("tag", f"not a valid tag: {tag!r}")
        return GitHub(repository=repository, tag_template=template, tag=tag, artifacts=self.artifact_ids(table))

    def downloads(self, table, direct, github, hosting):
        """[downloads] from; without the section, the only configured destination."""
        if table is None:
            configured = [name for name, section in (("direct", direct), ("github", github)) if section]
            if len(configured) != 1 or (configured == ["direct"] and hosting.public_base_url is None):
                return None
            table = _Table({"from": configured[0]}, "downloads", self.problems)
        host = table.str("from", _REQUIRED)
        if isinstance(host, str) and host not in ("direct", "github"):
            return table.fail("from", "must be direct or github")
        if host is _INVALID:
            return host
        destination = {"direct": direct, "github": github}[host]
        if destination is None:
            return table.fail("from", f"{host} requires a [{host}] section")
        if host == "github":
            if not isinstance(destination.repository, str) or not isinstance(destination.tag, str):
                return _INVALID
            base_url = f"https://github.com/{destination.repository}/releases/download/{destination.tag}"
        elif hosting.public_base_url is None:
            return table.fail("from", "direct requires hosting.public_base_url")
        else:
            base_url = f"{hosting.public_base_url.rstrip('/')}/{hosting.release_prefix}"
        published = destination.artifacts if isinstance(destination.artifacts, tuple) else ()
        return Downloads(host=host, base_url=base_url, published=frozenset(published))

    def hosting(self, table, project):
        table = table or _Table({}, "hosting", self.problems)
        url = table.str("public_base_url")
        if isinstance(url, str) and not url.startswith("https://"):
            url = table.fail("public_base_url", "must be an https:// URL")
        for legacy in ("apt_prefix", "rpm_prefix"):
            if table.has(legacy):
                table.read.add(legacy)
                table.fail(legacy, f"replaced by [hosting.{legacy[:3]}] prefix = ...")
        apt = table.table("apt")
        for moved in ("origin", "label"):
            if apt is not None and apt.has(moved):
                apt.read.add(moved)
                apt.fail(moved, f"moved to [hosting] {moved} = ...")
        rpm = table.table("rpm")
        apk = table.table("apk")
        if table.has("aur"):
            table.read.add("aur")
            table.fail("aur", "removed: move maintainer to [aur]; host and ssh_user are fixed")
        hosting = Hosting(
            public_base_url=url,
            origin=table.str("origin", project.id, pattern=SAFE_IDENTIFIER),
            label=_single_line(table, "label", project.name),
            release_prefix=self.object_prefix(table, "release_prefix", "releases"),
            apt=apt
            and AptHosting(
                prefix=self.object_prefix(apt, "prefix", "apt"),
                suite=apt.str("suite", "stable", pattern=SAFE_IDENTIFIER),
                component=apt.str("component", "main", pattern=SAFE_IDENTIFIER),
                history=_history(apt),
            ),
            rpm=rpm and RpmHosting(prefix=self.object_prefix(rpm, "prefix", "rpm"), history=_history(rpm)),
            apk=apk and ApkHosting(prefix=self.object_prefix(apk, "prefix", "alpine"), history=_history(apk)),
        )
        for section in (apt, rpm, apk):
            if section is not None:
                section.close()
        table.close()
        return hosting

    def aur(self, table, project):
        moved = {
            "source_pkgbuild": "[aur.source] recipe",
            "git_pkgbuild": "[aur.git] recipe",
            "package_name": "[aur.source] name",
            "git_package": "[aur.git] name",
            "binary_package": "[aur.bin] name",
            "binary": "[aur.bin], an empty table",
            "depends": "[aur.bin] depends",
            "provides": "[aur.git] and [aur.bin] provides",
            "conflicts": "[aur.git] and [aur.bin] conflicts",
        }
        for kind in ("source", "git"):
            if isinstance(table.data.get(kind), str):
                moved[kind] = f"[aur.{kind}] recipe"
        for key, new in moved.items():
            if table.has(key):
                table.read.add(key)
                table.fail(key, f"moved to {new}")
        source = table.table("source") if isinstance(table.data.get("source"), dict) else None
        canonical = project.id
        if source is not None:
            canonical = source.str("name", project.id, pattern=SAFE_IDENTIFIER)
        packages = []
        for kind in AUR_KINDS:
            entry = source if kind == "source" else table.table(kind) if isinstance(table.data.get(kind), dict) else None
            if entry is None:
                continue
            default_name = canonical if kind == "source" else f"{canonical}-{kind}"
            packages.append(AurPackage(
                kind=kind,
                name=entry.str("name", default_name, pattern=SAFE_IDENTIFIER),
                recipe=None if kind == "bin" else self.path(entry, "recipe", _REQUIRED, kind="file"),
                depends=entry.str_list("depends") if kind == "bin" else (),
                provides=entry.str_list("provides", None),
                conflicts=entry.str_list("conflicts", None),
            ))
            entry.close()
        if not packages and not any(key in moved for key in table.data):
            table.fail("source", "add [aur.source], [aur.git], or [aur.bin]")
        aur = Aur(
            srcinfo_helper_image=self.helper_image(table, "srcinfo_helper_image", DEFAULT_IMAGES["aur"] or _REQUIRED),
            maintainer=table.str("maintainer", project.maintainer),
            canonical=canonical,
            packages=tuple(packages),
        )
        names = [package.name for package in packages]
        if len(set(names)) != len(names):
            table.fail("source", f"package names must differ: {', '.join(names)}")
        if isinstance(project.version, str) and isinstance(canonical, str):
            for package in packages:
                if _INVALID in (package.name, package.provides, package.conflicts):
                    continue
                try:
                    aur.relationships(project.version, package)
                except ValueError as error:
                    self.problems.append(f"aur.{package.kind}.{error}")
        return aur

    def homebrew(self, table, project_id, artifacts):
        tap = table.str("tap", _REQUIRED, pattern=re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"))
        default_remote = None
        if isinstance(tap, str):
            owner, repository = tap.split("/", 1)
            default_remote = f"git@github.com:{owner}/homebrew-{repository}.git"
        assets = []
        for entry in table.tables("assets"):
            destination = entry.str("destination", _REQUIRED)
            if isinstance(destination, str) and destination not in HOMEBREW_INSTALL_METHODS:
                methods = ", ".join(sorted(HOMEBREW_INSTALL_METHODS))
                destination = entry.fail("destination", f"must be one of: {methods}")
            assets.append(HomebrewAsset(source=str(self.relative(entry, "source")), destination=destination))
            entry.close()
        archives = []
        entries = table.table("archives")
        if entries is None:
            table.fail("archives", "required: { macos_amd64 = ID, macos_arm64 = ID, linux_amd64 = ID, ... }")
        else:
            renamed = {"x86_64": "macos_amd64", "arm64": "macos_arm64", "universal": "macos"}
            for key in entries.data:
                artifact_id = entries.str(key, _REQUIRED)
                if key in renamed:
                    entries.fail(key, f"renamed to {renamed[key]}")
                elif key not in HOMEBREW_ARCHIVES:
                    entries.fail(key, f"must be one of: {', '.join(HOMEBREW_ARCHIVES)}")
                elif isinstance(artifact_id, str):
                    if artifact_id in artifacts:
                        os, cpu = HOMEBREW_ARCHIVES[key]
                        archives.append(HomebrewArchive(artifact=artifacts[artifact_id], os=os, cpu=cpu))
                    else:
                        entries.fail(key, f"unknown artifact ID {artifact_id!r}")
            keys = set(entries.data)
            if keys & set(HOMEBREW_ARCHIVES) and not keys & set(renamed):
                macos = sorted(key for key in keys if key.startswith("macos"))
                linux = sorted(key for key in keys if key.startswith("linux"))
                if macos not in ([], ["macos"], ["macos_amd64", "macos_arm64"]):
                    table.fail("archives", "macOS needs macos_amd64 and macos_arm64, or one universal macos")
                if linux not in ([], ["linux_amd64", "linux_arm64"]):
                    table.fail("archives", "Linux needs linux_amd64 and linux_arm64")
            elif not keys:
                table.fail("archives", "must not be empty")
            entries.close()
        binary = self.relative(table, "binary", project_id)
        return Homebrew(
            tap=tap,
            formula=table.str("formula", _REQUIRED, pattern=re.compile(r"[a-z0-9][a-z0-9+._-]*")),
            remote=table.str("remote", default_remote),
            branch=table.str("branch", "main"),
            binary=str(binary),
            assets=tuple(assets),
            archives=tuple(archives),
        )

    def docker(self, table, build):
        image = table.str("image", _REQUIRED)
        if isinstance(image, str) and (
            not DOCKER_IMAGE.fullmatch(image) or "//" in image or ".." in image or ":" in image.rsplit("/", 1)[-1]
        ):
            image = table.fail("image", "must be an OCI image name without a tag or digest")
        return Docker(
            image=image,
            dockerfile=self.path(table, "dockerfile", "Dockerfile.runtime", kind="file"),
            context=self.path(table, "context", ".", kind="directory", allow_root=True),
            archs=self.archs(table, "platforms", tuple(arch.platform for arch in build.archs)),
            target=table.str("target", pattern=SAFE_IDENTIFIER),
            publish_latest=table.bool("publish_latest", False),
            args=table.scalars("args"),
        )


def _render(table, name, template, version):
    """Expand {version}, the only placeholder release.toml supports."""
    try:
        rendered = template.format(version=version)
    except (IndexError, KeyError, ValueError):
        rendered = None
    if rendered is None or "{" in rendered or "}" in rendered:
        return table.fail(name, "may only contain the {version} placeholder")
    return rendered


def _check_references(problems, artifacts, destinations, downloads, aur, homebrew):
    """Every referenced ID exists, and every downloaded file is published by [downloads].from."""
    for name, destination in destinations.items():
        if destination is not None and isinstance(destination.artifacts, tuple):
            for artifact_id in destination.artifacts:
                if artifact_id not in artifacts:
                    known = ", ".join(sorted(artifacts))
                    problems.append(f"{name}.artifacts: unknown ID {artifact_id!r}; known: {known}")
    needs = {}
    if aur is not None and aur.package("bin"):
        needs["aur.bin"] = AUR_ARCHIVES
    if homebrew is not None:
        needs["homebrew.archives"] = tuple(archive.artifact.id for archive in homebrew.archives)
    for key, ids in needs.items():
        if downloads is None:
            problems.append(f"{key}: requires [downloads] from = ...")
        elif isinstance(downloads, Downloads):
            missing = [artifact_id for artifact_id in ids if artifact_id not in downloads.published]
            if missing:
                problems.append(f"{key}: [downloads] from = {downloads.host} does not publish {', '.join(missing)}")


def _history(table):
    value = table.str("history")
    if isinstance(value, str) and value not in HISTORY:
        return table.fail("history", f"must be one of: {', '.join(HISTORY)}")
    return value


def _single_line(table, name, default):
    value = table.str(name, default)
    if isinstance(value, str) and any(ord(char) < 32 or ord(char) == 127 for char in value):
        return table.fail(name, "must not contain control characters")
    return value


def load_config(path):
    """Read and validate a release.toml file."""
    path = Path(path).resolve()
    try:
        with path.open("rb") as file:
            data = tomllib.load(file)
    except FileNotFoundError:
        raise ConfigError(path, ["not found"]) from None
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(path, [str(error)]) from None
    return parse_config(data, path.parent, path)


def parse_config(data, root, path="release.toml"):
    problems = []
    top = _Table(data, "", problems)
    pin = top.str("yesb", _REQUIRED)
    if isinstance(pin, str) and pin != __version__:
        raise ConfigError(
            path,
            [f"requires yesb {pin}; running {__version__}\n       run: uvx yesb@{pin} ..."],
        )
    project_table = top.table("project")
    if project_table is None:
        raise ConfigError(path, ["project: required"])

    parser = _Parser(root.resolve(), problems)
    project = parser.project(project_table)
    project_table.close()

    def section(name, parse, *args):
        table = top.table(name)
        if table is None:
            return None
        value = parse(table, *args)
        table.close()
        return value

    build = section("build", parser.build) or parser.build(_Table({}, "build", problems))
    package = parser.package(top, project.id)
    deb = section("deb", parser.deb, project.id)
    rpm = section("rpm", parser.rpm, project.id)
    apk = section("apk", parser.apk, project)
    if top.has("release"):
        top.read.add("release")
        problems.append("release.artifacts: replaced by [artifacts.<id>] and [direct].artifacts")
    artifacts = parser.artifacts(top.table("artifacts"), project, build, deb, rpm, apk)
    direct = section("direct", parser.direct)
    github = section("github", parser.github, project)
    hosting = parser.hosting(top.table("hosting"), project)
    downloads_table = top.table("downloads")
    downloads = parser.downloads(downloads_table, direct, github, hosting)
    if downloads_table is not None:
        downloads_table.close()
    aur = section("aur", parser.aur, project)
    homebrew = section("homebrew", parser.homebrew, project.id, artifacts)
    docker = section("docker", parser.docker, build)
    install = section("install", lambda table: True) or False
    top.close()
    _check_references(problems, artifacts, {"direct": direct, "github": github}, downloads, aur, homebrew)
    for repository, format_section, format in (("apt", deb, "deb"), ("rpm", rpm, "rpm"), ("apk", apk, "apk")):
        section = getattr(hosting, repository)
        if section is not None:
            if format_section is None:
                problems.append(f"hosting.{repository}: requires [{format}]")
            if section.history == "github" and repository == "apk":
                problems.append("hosting.apk.history: must be direct; github is supported for apt and rpm only")
            elif section.history == "github":
                key = f"hosting.{repository}.history"
                if github is None:
                    problems.append(f"{key}: github requires a [github] section")
                elif isinstance(github.artifacts, tuple):
                    needed = [f"{format}.{arch.deb}" for arch in build.archs]
                    missing = [artifact_id for artifact_id in needed if artifact_id not in github.artifacts]
                    if missing:
                        problems.append(f"{key}: github.artifacts must include {', '.join(missing)}")
                if hosting.public_base_url is None:
                    problems.append(f"{key}: github requires hosting.public_base_url to check the redirect")

    if install:
        tar = downloads and any(f"tar.{arch.deb}" in downloads.published for arch in build.archs)
        if not (hosting.apt or hosting.rpm or hosting.apk or tar):
            problems.append(
                "install: needs [hosting.apt], [hosting.rpm], [hosting.apk], or a tar.<arch> that [downloads].from publishes"
            )
        if (hosting.apt or hosting.rpm or hosting.apk) and hosting.public_base_url is None:
            problems.append("install: requires hosting.public_base_url for the package repositories")

    if deb or rpm or apk:
        for name in ("description", "maintainer", "license"):
            if getattr(project, name) is None:
                problems.append(f"project.{name}: required to build deb, rpm, and apk packages")

    if problems:
        raise ConfigError(path, problems)
    return Config(
        root=root.resolve(),
        project=project,
        build=build,
        package=package,
        deb=deb,
        rpm=rpm,
        apk=apk,
        artifacts=artifacts,
        direct=direct,
        github=github,
        downloads=downloads,
        hosting=hosting,
        aur=aur,
        homebrew=homebrew,
        docker=docker,
        install=install,
    )
