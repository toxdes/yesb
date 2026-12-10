"""Parse release.toml into the typed model, reporting every problem at once."""

import dataclasses
import difflib
import re
import tomllib
from pathlib import Path, PurePosixPath

from yesb import __version__
from yesb.config.model import (
    AUR_KINDS,
    DEB_RELATIONS,
    DEB_SCRIPTS,
    HISTORY,
    HOMEBREW_ARCHIVES,
    INSTALL_SCRIPT,
    LINT_TOOLS,
    PLATFORM_SECTIONS,
    REPOSITORY_FORMATS,
    RPM_RELATIONS,
    RPM_SCRIPTS,
    Apk,
    ApkRepository,
    AppImage,
    AptRepository,
    Arch,
    Artifact,
    Aur,
    AurPackage,
    Bucket,
    Build,
    Config,
    Deb,
    Docker,
    GitHub,
    HelperImages,
    Homebrew,
    HomebrewArchive,
    HomebrewAsset,
    InstallScript,
    LintOverride,
    Package,
    Project,
    Rpm,
    RpmRepository,
    apk_version,
    package_version,
)
from yesb.config.show import render
from yesb.helpers.images import DEFAULT_IMAGES
from yesb.paths import safe_object_path

ARTIFACT_ID = re.compile(r"[a-z0-9][a-z0-9._-]*")
SAFE_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9+_.-]*")
SAFE_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9+._~]*")
PROJECT_VERSION = re.compile(r"[0-9][A-Za-z0-9+._]*(?:-[A-Za-z][A-Za-z0-9.]*)?")
PINNED_IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+-]*@sha256:[0-9a-f]{64}")
DOCKER_IMAGE = re.compile(r"(?:[a-z0-9.-]+:[0-9]+/)?[a-z0-9](?:[a-z0-9._/-]*[a-z0-9])?")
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
    """A TOML table that records type errors and defaults, and rejects keys nobody read."""

    def __init__(self, data, label, problems, defaults):
        self.data = data
        self.label = label
        self.problems = problems
        self.defaults = defaults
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
            if default is not None and default not in ((), [], {}):
                self.defaults.append((self.label, name, default))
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
        return _Table(value, self.key(name), self.problems, self.defaults)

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
            tables.append(_Table(value, label, self.problems, self.defaults))
        return tables

    def close(self):
        """Report keys that no parser consumed."""
        for name in sorted(set(self.data) - self.read):
            hint = difflib.get_close_matches(name, sorted(self.read), n=1)
            suffix = f" (did you mean '{hint[0]}'?)" if hint else ""
            self.problems.append(f"{self.key(name)}: unknown key{suffix}")


class _Parser:
    def __init__(self, root, problems, defaults):
        self.root = root
        self.problems = problems
        self.defaults = defaults
        self.names = {}
        self.uses = []
        self.artifacts = {}
        self.aur_names = []
        self.version = _INVALID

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

    def archs(self, table, name, default):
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

    def helper_images(self, table):
        table = table or _Table({}, "helper_images", self.problems, self.defaults)
        images = {}
        for name, default in (("apt", "deb"), ("rpm", "rpm"), ("aur", "aur")):
            value = table.str(name, DEFAULT_IMAGES[default])
            if isinstance(value, str) and not PINNED_IMAGE.fullmatch(value):
                value = table.fail(name, "must be pinned by sha256 digest")
            images[name] = value
        table.close()
        return HelperImages(**images)

    def resolve(self, table, name, values, scope=None):
        """Artifact IDs that names from release.toml stand for, in order, each once.

        Inside [packages.<scope>], a format name such as archive means that package's files.
        """
        ids = []
        for value in values:
            scoped = f"{scope}.{value}" if scope and value in PLATFORM_SECTIONS else value
            if scoped not in self.names:
                defined = sorted(key for key in self.names if key.count(".") < 2)
                hint = difflib.get_close_matches(scoped, sorted(self.names), n=1)
                suffix = f" (did you mean '{hint[0]}'?)" if hint else ""
                table.fail(name, f"{scoped!r} is not defined{suffix}; defined: {', '.join(defined) or '(none)'}")
                continue
            ids += [artifact_id for artifact_id in self.names[scoped] if artifact_id not in ids]
        return tuple(ids)

    def store_artifacts(self, table, required):
        values = table.str_list("artifacts", _REQUIRED if required else ())
        if not isinstance(values, tuple):
            return ()
        if required and not values:
            table.fail("artifacts", "must not be empty")
        if len(set(values)) != len(values):
            table.fail("artifacts", "must not repeat a name")
        return self.resolve(table, "artifacts", values)

    def source(self, table, needs=(), required=True):
        """from = bucket or github: where a channel downloads; checked once the stores are parsed."""
        value = table.str("from", _REQUIRED if required else None)
        if isinstance(value, str) and value not in ("bucket", "github"):
            return table.fail("from", "must be bucket or github")
        if isinstance(value, str):
            self.uses.append((table.key("from"), value, tuple(needs)))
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
        for name in ("description", "long_description"):
            if table.has(name):
                table.read.add(name)
                table.fail(name, f"moved to [packages.<name>] {name}")
        return Project(
            id=project_id,
            name=table.str("name", project_id),
            version=version,
            maintainer=table.str("maintainer"),
            homepage=table.str("homepage"),
            repository=table.str("repository"),
            license=table.str("license"),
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

    def build(self, table, builds):
        return Build(
            dockerfile=self.path(table, "dockerfile", "Dockerfile"),
            context=self.path(table, "context", ".", kind="directory", allow_root=True),
            output_dir=self.path(table, "output_dir", "dist"),
            archs=self.archs(table, "platforms", _REQUIRED if builds else ("linux/amd64",)),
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

    def package(self, name, table, project, build):
        """[packages.<name>] and its format sections; channels come later, once every name is known."""

        def section(key, parse):
            entry = table.table(key)
            if entry is None:
                return None
            value = parse(entry)
            entry.close()
            return value

        archive = section("archive", lambda entry: True) or False
        appimage = section("appimage", lambda entry: AppImage(
            stage=entry.str("stage", _REQUIRED, pattern=SAFE_IDENTIFIER),
            binary=self.package_path(entry, "binary", f"/usr/bin/{name}"),
            icon=self.package_path(entry, "icon", None),
            desktop=self.package_path(entry, "desktop", None),
        ))
        package = Package(
            name=name,
            description=table.str("description"),
            long_description=self.text(table, "long_description"),
            stage=table.str("stage", _REQUIRED, pattern=SAFE_IDENTIFIER),
            deb=section("deb", self.deb),
            rpm=section("rpm", self.rpm),
            apk=section("apk", lambda entry: self.apk(entry, name, project)),
            archive=archive,
            appimage=appimage,
            aur=None,
            homebrew=None,
            install_script=None,
        )
        if (package.deb or package.rpm or package.apk) and package.description is None:
            table.fail("description", "required to build deb, rpm, and apk packages")
        self.register(package, project, build, table.has(INSTALL_SCRIPT))
        return package

    def channels(self, package, table, project, artifacts):
        """The package with its [install_script], [aur], and [homebrew], which name built files."""
        found = {}
        for key, parse in (
            (INSTALL_SCRIPT, lambda entry: self.install_script(entry, package.name)),
            ("aur", lambda entry: self.aur(entry, package, project)),
            ("homebrew", lambda entry: self.homebrew(entry, package.name, artifacts)),
        ):
            entry = table.table(key)
            if entry is not None:
                found[key] = parse(entry)
                entry.close()
        return dataclasses.replace(package, **found)

    def register(self, package, project, build, install_script):
        """Name package's files: <package>.<format>.<arch>, <package>.<format>, and <format> for every package."""
        name, version = package.name, project.version
        releases = (package.rpm and package.rpm.release, package.apk and package.apk.release)
        if _INVALID in (name, version, *releases):
            return
        for section in ("deb", "rpm", "apk", "archive", "appimage"):
            if getattr(package, section):
                for group in (f"{name}.{section}", section):
                    self.names.setdefault(group, ())
        for arch in build.archs:
            files = {
                "deb": package.deb and f"{name}_{version}_{arch.deb}.deb",
                "rpm": package.rpm and f"{name}-{version.replace('-', '.')}-{package.rpm.release}.{arch.rpm}.rpm",
                "apk": package.apk and f"{name}-{apk_version(version, package.apk.release)}.{arch.rpm}.apk",
                "archive": package.archive and f"{name}_{version}_linux_{arch.deb}.tar.gz",
                "appimage": package.appimage and f"{name}-{version}-{arch.rpm}.AppImage",
            }
            for section, file in files.items():
                if file:
                    artifact_id = f"{name}.{section}.{arch.deb}"
                    self.add(Artifact(artifact_id, file, format=PLATFORM_SECTIONS[section], arch=arch, package=name),
                             f"{name}.{section}", section)
        if install_script:
            artifact_id = f"{name}.{INSTALL_SCRIPT}"
            self.add(Artifact(artifact_id, f"{name}-install.sh", format="install", package=name), INSTALL_SCRIPT)

    def add(self, artifact, *groups):
        """Record artifact under its ID and each group name."""
        self.artifacts[artifact.id] = artifact
        self.names[artifact.id] = (artifact.id,)
        for group in groups:
            self.names[group] = (*self.names.get(group, ()), artifact.id)

    def relations(self, table, fields, grammar, version):
        """Map control fields or tags to their declared values, with {version} as this release's version."""
        relations = {}
        for key, field in fields.items():
            values = self.dependencies(table, key, grammar, version)
            if values:
                relations[field] = values
        return relations

    def dependencies(self, table, key, grammar, version):
        """A list of package relations; {version} pins the release, such as example (= {version})."""
        values = table.str_list(key)
        if not isinstance(values, tuple):
            return values
        rendered = []
        for value in values:
            value = value.replace("{version}", version) if isinstance(version, str) else value
            if not grammar.fullmatch(value):
                table.fail(key, f"invalid package relation: {value!r}")
            rendered.append(value)
        return tuple(rendered)

    def scripts(self, table, names):
        scripts = table.table("scripts")
        if scripts is None:
            return {}
        paths = {name: self.path(scripts, name, None, kind="file") for name in names if scripts.has(name)}
        scripts.close()
        return paths

    def repository(self, table, target):
        """[repositories.<target>]: a repository in the bucket and its history."""
        model, prefix, history, extra = {
            "apt": (AptRepository, "apt", HISTORY, {"suite": "stable", "component": "main"}),
            "rpm": (RpmRepository, "rpm", HISTORY, {}),
            "apk": (ApkRepository, "alpine", ("bucket",), {}),
        }[target]
        from_ = table.str("from", _REQUIRED)
        if isinstance(from_, str) and from_ != "bucket":
            table.fail("from", "must be bucket")
        value = table.str("history")
        if isinstance(value, str) and value not in history:
            if value in HISTORY:
                value = table.fail("history", f"must be {' or '.join(history)}; {value} is supported for apt and rpm only")
            else:
                value = table.fail("history", f"must be one of: {', '.join(history)}")
        repository = model(
            prefix=self.object_prefix(table, "prefix", prefix),
            history=value,
            **{key: table.str(key, default, pattern=SAFE_IDENTIFIER) for key, default in extra.items()},
        )
        if from_ == "bucket":
            self.uses.append((table.key("from"), from_, ()))
        if value == "github":
            format = REPOSITORY_FORMATS[target]
            self.uses.append((table.key("history"), "github", self.names.get(format, ())))
        return repository

    def declared_artifacts(self, table, packages):
        """[artifacts.<name>]: files built elsewhere, published by name."""
        files = {artifact.file for artifact in self.artifacts.values()}
        reserved = (*PLATFORM_SECTIONS, INSTALL_SCRIPT, "tar", *packages)
        for artifact_id, value in table.data.items():
            table.read.add(artifact_id)
            label = table.key(artifact_id)
            if not isinstance(value, dict):
                self.problems.append(f"{label}: must be a table with file = ...; pattern lists are removed")
                continue
            if not ARTIFACT_ID.fullmatch(artifact_id):
                self.problems.append(f"{label}: name must be lowercase letters, digits, '.', '_' or '-'")
                continue
            if artifact_id.split(".", 1)[0] in reserved:
                self.problems.append(f"{label}: names starting with a format or package name are reserved")
                continue
            entry = _Table(value, label, self.problems, self.defaults)
            file = entry.str("file", _REQUIRED)
            if isinstance(file, str):
                file = _render(entry, "file", file, self.version)
            if isinstance(file, str):
                if PurePosixPath(file).name != file or file in {".", ".."} or "\\" in file:
                    file = entry.fail("file", "must be a filename")
                elif file in files:
                    file = entry.fail("file", "duplicates another artifact")
                files.add(file)
            source = self.path(entry, "source", _REQUIRED) if entry.has("source") else None
            self.add(Artifact(artifact_id, file, source=source))
            entry.close()

    def package_version(self):
        return package_version(self.version) if isinstance(self.version, str) else None

    def deb(self, table):
        return Deb(
            relations=self.relations(table, DEB_RELATIONS, DEB_RELATION, self.package_version()),
            scripts=self.scripts(table, DEB_SCRIPTS),
            section=table.str("section", "utils"),
            priority=table.str("priority", "optional"),
        )

    def rpm(self, table):
        return Rpm(
            release=table.str("release", "1", pattern=SAFE_VERSION),
            relations=self.relations(table, RPM_RELATIONS, RPM_RELATION, self.package_version()),
            scripts=self.scripts(table, RPM_SCRIPTS),
        )

    def apk(self, table, name, project):
        release = table.str("release", "0", pattern=re.compile(r"[0-9]+"))
        version = apk_version(project.version, release) if isinstance(project.version, str) and isinstance(release, str) else None
        apk = Apk(
            release=release,
            stage=table.str("stage", pattern=SAFE_IDENTIFIER),
            depends=self.dependencies(table, "depends", APK_RELATION, version),
        )
        if isinstance(project.version, str) and isinstance(apk.release, str):
            version = apk_version(project.version, apk.release)
            if not APK_VERSION.fullmatch(version):
                self.problems.append(
                    f"packages.{name}.apk: version {project.version!r} is {version!r} on Alpine, which apk rejects; "
                    "use numbers and dots with an optional -alpha, -beta, -pre, or -rc suffix"
                )
        return apk

    def bucket(self, table, project, repositories):
        url = table.str("url", _REQUIRED)
        if isinstance(url, str) and not url.startswith("https://"):
            url = table.fail("url", "must be an https:// URL")
        return Bucket(
            url=url,
            origin=table.str("origin", _REQUIRED if repositories else project.id, pattern=SAFE_IDENTIFIER),
            label=_single_line(table, "label", project.name),
            prefix=self.object_prefix(table, "prefix", "releases"),
            artifacts=self.store_artifacts(table, required=False),
        )

    def github(self, table, project):
        url = GITHUB_URL.fullmatch(project.repository) if isinstance(project.repository, str) else None
        repository = table.str("repository", url.group(1) if url else _REQUIRED, pattern=GITHUB_REPOSITORY)
        tag = table.str("tag", _REQUIRED)
        template = tag
        if isinstance(tag, str):
            tag = _render(table, "tag", tag, project.version)
        if isinstance(tag, str) and (not GIT_TAG.fullmatch(tag) or ".." in tag or tag.endswith(".lock")):
            tag = table.fail("tag", f"not a valid tag: {tag!r}")
        return GitHub(
            repository=repository, tag_template=template, tag=tag, artifacts=self.store_artifacts(table, required=True)
        )

    def install_script(self, table, name):
        archives = self.names.get(f"{name}.archive", ())
        if table.has("from") and not archives:
            table.read.add("from")
            return InstallScript(download_from=table.fail("from", "downloads the archive; add [packages.<name>.archive]"))
        return InstallScript(download_from=self.source(table, archives, required=False))

    def aur(self, table, package, project):
        source = table.table("source") if isinstance(table.data.get("source"), dict) else None
        canonical = package.name
        if source is not None:
            canonical = source.str("name", package.name, pattern=SAFE_IDENTIFIER)
        archives = self.names.get(f"{package.name}.archive", ())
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
                download_from=self.source(entry, archives) if kind == "bin" else None,
            ))
            entry.close()
        if any(entry.kind == "bin" for entry in packages) and not archives:
            table.fail("bin", "downloads the archive; add [packages.<name>.archive]")
        if not packages:
            table.fail("source", "add [aur.source], [aur.git], or [aur.bin]")
        aur = Aur(
            maintainer=table.str("maintainer", project.maintainer),
            canonical=canonical,
            packages=tuple(packages),
        )
        names = [entry.name for entry in packages]
        if len(set(names)) != len(names):
            table.fail("source", f"package names must differ: {', '.join(names)}")
        self.aur_names += [name for name in names if isinstance(name, str)]
        if isinstance(project.version, str) and isinstance(canonical, str):
            for entry in packages:
                if _INVALID in (entry.name, entry.provides, entry.conflicts):
                    continue
                try:
                    aur.relationships(project.version, entry)
                except ValueError as error:
                    self.problems.append(f"{table.key(entry.kind)}.{error}")
        return aur

    def homebrew(self, table, name, artifacts):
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
            table.fail("archives", "required: { macos_amd64 = NAME, macos_arm64 = NAME, linux = NAME, ... }")
        else:
            renamed = {"x86_64": "macos_amd64", "arm64": "macos_arm64", "universal": "macos"}
            keys = {}
            for key in entries.data:
                value = entries.str(key, _REQUIRED)
                if key in renamed:
                    entries.fail(key, f"renamed to {renamed[key]}")
                elif key not in (*HOMEBREW_ARCHIVES, "linux"):
                    entries.fail(key, f"must be one of: {', '.join((*HOMEBREW_ARCHIVES, 'linux'))}")
                elif isinstance(value, str):
                    ids = self.resolve(entries, key, [value], scope=name)
                    if key == "linux":
                        arches = {artifacts[artifact_id].arch: artifact_id for artifact_id in ids}
                        if not ids:
                            continue
                        if None in arches or len(arches) != len(ids):
                            entries.fail(key, f"{value!r} must name one file per platform, such as archive")
                            continue
                        keys.update({f"linux_{arch.deb}": artifact_id for arch, artifact_id in arches.items()})
                    elif len(ids) > 1:
                        entries.fail(key, f"{value!r} names {len(ids)} files; name one, such as {ids[0]!r}")
                    elif ids:
                        keys[key] = ids[0]
            for key, artifact_id in keys.items():
                os, cpu = HOMEBREW_ARCHIVES[key]
                archives.append(HomebrewArchive(artifact=artifacts[artifact_id], os=os, cpu=cpu))
            if keys and not set(entries.data) & set(renamed):
                macos = sorted(key for key in keys if key.startswith("macos"))
                linux = sorted(key for key in keys if key.startswith("linux"))
                if macos not in ([], ["macos"], ["macos_amd64", "macos_arm64"]):
                    table.fail("archives", "macOS needs macos_amd64 and macos_arm64, or one universal macos")
                if linux not in ([], ["linux_amd64", "linux_arm64"]):
                    table.fail("archives", "Linux needs linux_amd64 and linux_arm64")
            elif not entries.data:
                table.fail("archives", "must not be empty")
            entries.close()
        binary = self.relative(table, "binary", name)
        return Homebrew(
            tap=tap,
            download_from=self.source(table, tuple(archive.artifact.id for archive in archives)),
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


def _check_uses(problems, uses, stores, artifacts):
    """Each from names a store that exists and publishes what its channel downloads."""
    for key, name, needs in uses:
        store = stores.get(name)
        if store is None:
            problems.append(f"{key}: {name} requires a [{name}] section")
            continue
        missing = [artifact_id for artifact_id in needs if artifact_id not in store.artifacts]
        if missing:
            problems.append(f"{key}: [{name}] artifacts must include {', '.join(_names(missing, artifacts))}")


def _names(ids, artifacts):
    """Artifact IDs as release.toml names them: <package>.<format> for its files per platform, else the ID."""
    names = []
    for artifact_id in ids:
        artifact = artifacts.get(artifact_id)
        name = artifact_id.rsplit(".", 1)[0] if artifact and artifact.arch else artifact_id
        if name not in names:
            names.append(name)
    return names


def _single_line(table, name, default):
    value = table.str(name, default)
    if isinstance(value, str) and any(ord(char) < 32 or ord(char) == 127 for char in value):
        return table.fail(name, "must not contain control characters")
    return value


def _read(path):
    try:
        with path.open("rb") as file:
            return tomllib.load(file)
    except FileNotFoundError:
        raise ConfigError(path, ["not found"]) from None
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(path, [str(error)]) from None


def load_config(path):
    """Read and validate a release.toml file."""
    path = Path(path).resolve()
    return parse_config(_read(path), path.parent, path)


def resolved_toml(path):
    """Validate release.toml and return it with every default written in."""
    path = Path(path).resolve()
    data, defaults = _read(path), []
    parse_config(data, path.parent, path, defaults)
    return render(data, defaults)


MOVED_TO_PACKAGES = ("deb", "rpm", "apk", "archive", "appimage", "aur", "homebrew", "install_script")
REMOVED_SECTIONS = {
    "release": "release.artifacts: replaced by [artifacts.<name>] and [bucket] or [github] artifacts",
    "hosting": "hosting: replaced by [bucket] url, origin, label, prefix and [repositories.apt], "
    "[repositories.rpm], [repositories.apk]",
    "direct": "direct: moved to [bucket] artifacts",
    "downloads": "downloads: removed; set from in [packages.<name>.aur.bin], [packages.<name>.homebrew], "
    "and [packages.<name>.install_script]",
    "install": "install: replaced by [packages.<name>.install_script]",
    "package": "package: removed; install files in a Dockerfile stage named by [packages.<name>] stage",
    **{
        name: f"{name}: moved to [packages.<name>.{name}]; repository settings moved to [repositories.<target>]"
        for name in MOVED_TO_PACKAGES
    },
}
PACKAGE_NAME = re.compile(r"[a-z0-9][a-z0-9+-]*")


def parse_config(data, root, path="release.toml", defaults=None):
    """Validate release.toml data. defaults, when given, collects (table, key, value) for each default applied."""
    problems = []
    defaults = [] if defaults is None else defaults
    top = _Table(data, "", problems, defaults)
    pin = top.str("yesb", _REQUIRED)
    if isinstance(pin, str) and pin != __version__:
        raise ConfigError(
            path,
            [f"requires yesb {pin}; running {__version__}\n       run: uvx yesb@{pin} ..."],
        )
    project_table = top.table("project")
    if project_table is None:
        raise ConfigError(path, ["project: required"])

    parser = _Parser(root.resolve(), problems, defaults)
    project = parser.project(project_table)
    parser.version = project.version
    project_table.close()

    def section(name, parse, *args):
        table = top.table(name)
        if table is None:
            return None
        value = parse(table, *args)
        table.close()
        return value

    for name, message in REMOVED_SECTIONS.items():
        if top.has(name):
            top.read.add(name)
            problems.append(message)

    package_tables = {}
    packages_table = top.table("packages")
    if packages_table is None:
        problems.append("packages: required; add [packages.<name>] with stage = ...")
    else:
        for name in packages_table.data:
            if not PACKAGE_NAME.fullmatch(name):
                packages_table.read.add(name)
                packages_table.fail(name, "name must be lowercase letters, digits, '+' or '-'")
            elif name in (*PLATFORM_SECTIONS, INSTALL_SCRIPT, "tar"):
                packages_table.read.add(name)
                packages_table.fail(name, "is a format name; pick another package name")
            else:
                package_tables[name] = packages_table.table(name)
        package_tables = {name: table for name, table in package_tables.items() if table is not None}
    builds = any(table.has(key) for table in package_tables.values() for key in ("deb", "rpm", "apk", "archive"))
    build = section("build", parser.build, builds) or parser.build(_Table({}, "build", problems, defaults), builds)
    packages = {name: parser.package(name, table, project, build) for name, table in package_tables.items()}
    artifacts_table = top.table("artifacts")
    if artifacts_table is not None:
        parser.declared_artifacts(artifacts_table, packages)
        artifacts_table.close()
    for name, table in package_tables.items():
        packages[name] = parser.channels(packages[name], table, project, parser.artifacts)
        table.close()
    if packages_table is not None:
        packages_table.close()
    if len(set(parser.aur_names)) != len(parser.aur_names):
        problems.append(f"aur: package names must differ across packages: {', '.join(parser.aur_names)}")

    repositories = {}
    repositories_table = top.table("repositories")
    if repositories_table is not None:
        for target in repositories_table.data:
            repositories_table.read.add(target)
            if target not in REPOSITORY_FORMATS:
                repositories_table.fail(target, f"must be one of: {', '.join(REPOSITORY_FORMATS)}")
                continue
            table = repositories_table.table(target)
            if table is None:
                continue
            repositories[target] = parser.repository(table, target)
            table.close()
            format = REPOSITORY_FORMATS[target]
            if not any(package.section(format) for package in packages.values()):
                problems.append(f"repositories.{target}: no package has [packages.<name>.{format}]")
        repositories_table.close()

    bucket = section("bucket", parser.bucket, project, bool(repositories))
    github = section("github", parser.github, project)
    helper_images = parser.helper_images(top.table("helper_images"))
    lint_overrides = parser.lint_overrides(top.table("lint"))
    docker = section("docker", parser.docker, build)
    top.close()

    _check_uses(problems, parser.uses, {"bucket": bucket, "github": github}, parser.artifacts)

    for package in packages.values():
        script = package.install_script
        if script and not repositories and script.download_from is None:
            problems.append(
                f"packages.{package.name}.install_script: needs a [repositories.<target>] "
                "or from = bucket or github with [packages.<name>.archive]"
            )
    for name, attribute in (("apt", "deb"), ("rpm", "rpm"), ("aur", "aur")):
        if any(getattr(package, attribute) for package in packages.values()) and getattr(helper_images, name) is None:
            problems.append(f"helper_images.{name}: required; this yesb version names no default image")

    if any(package.deb or package.rpm or package.apk for package in packages.values()):
        for name in ("maintainer", "license"):
            if getattr(project, name) is None:
                problems.append(f"project.{name}: required to build deb, rpm, and apk packages")

    if problems:
        raise ConfigError(path, problems)
    return Config(
        root=root.resolve(),
        project=project,
        build=build,
        packages=packages,
        repositories=repositories,
        lint_overrides=lint_overrides,
        artifacts=parser.artifacts,
        bucket=bucket,
        github=github,
        helper_images=helper_images,
        docker=docker,
    )
