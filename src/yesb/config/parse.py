"""Parse release.toml into the typed model, reporting every problem at once."""

import difflib
import re
import tomllib
from pathlib import Path, PurePosixPath

from yesb import __version__
from yesb.config.model import (
    AUR_ARCHIVES,
    AUR_KINDS,
    DEB_RELATIONS,
    DEB_SCRIPTS,
    HISTORY,
    HOMEBREW_ARCHIVES,
    INSTALL_SCRIPT,
    LINT_TOOLS,
    PLATFORM_SECTIONS,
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
)
from yesb.config.show import render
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

    def moved_image(self, table, name, new):
        if table.has(name):
            table.read.add(name)
            table.fail(name, f"moved to [helper_images] {new} = ...")

    def resolve(self, table, name, values):
        """Artifact IDs that names from release.toml stand for, in order, each once."""
        ids = []
        for value in values:
            if value not in self.names:
                defined = sorted(key for key in self.names if "." not in key)
                hint = difflib.get_close_matches(value, sorted(self.names), n=1)
                suffix = f" (did you mean '{hint[0]}'?)" if hint else ""
                table.fail(name, f"{value!r} is not defined{suffix}; defined: {', '.join(defined) or '(none)'}")
                continue
            ids += [artifact_id for artifact_id in self.names[value] if artifact_id not in ids]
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
        appimage = top.table("appimage")
        package = Package(
            lint_overrides=self.lint_overrides(top.table("lint")),
            appimage=appimage
            and AppImage(
                binary=self.package_path(appimage, "binary", f"/usr/bin/{project_id}"),
                icon=self.package_path(appimage, "icon", None),
                desktop=self.package_path(appimage, "desktop", None),
            ),
        )
        if appimage is not None:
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

    def repository(self, table, name, prefix, history=HISTORY, **extra):
        """[<format>.repository]: a repository in the bucket, its history, and extra keys."""
        section = table.table("repository")
        if section is None:
            return None
        from_ = section.str("from", _REQUIRED)
        if isinstance(from_, str) and from_ != "bucket":
            section.fail("from", "must be bucket")
        value = section.str("history")
        if isinstance(value, str) and value not in history:
            if value == "direct":
                value = section.fail("history", "renamed to bucket")
            elif value in HISTORY:
                value = section.fail("history", f"must be {' or '.join(history)}; {value} is supported for apt and rpm only")
            else:
                value = section.fail("history", f"must be one of: {', '.join(history)}")
        repository = name(
            prefix=self.object_prefix(section, "prefix", prefix),
            history=value,
            **{key: section.str(key, default, pattern=SAFE_IDENTIFIER) for key, default in extra.items()},
        )
        if from_ == "bucket":
            self.uses.append((section.key("from"), from_, ()))
        section.close()
        return repository

    def deb(self, table, project_id):
        self.moved_image(table, "helper_image", "apt")
        return Deb(
            package_name=table.str("package_name", project_id, pattern=SAFE_IDENTIFIER),
            relations=self.relations(table, DEB_RELATIONS, DEB_RELATION),
            scripts=self.scripts(table, DEB_SCRIPTS),
            section=table.str("section", "utils"),
            priority=table.str("priority", "optional"),
            repository=self.repository(table, AptRepository, "apt", suite="stable", component="main"),
        )

    def rpm(self, table, project_id):
        self.moved_image(table, "helper_image", "rpm")
        return Rpm(
            package_name=table.str("package_name", project_id, pattern=SAFE_IDENTIFIER),
            release=table.str("release", "1", pattern=SAFE_VERSION),
            relations=self.relations(table, RPM_RELATIONS, RPM_RELATION),
            scripts=self.scripts(table, RPM_SCRIPTS),
            repository=self.repository(table, RpmRepository, "rpm"),
        )

    def apk(self, table, project):
        apk = Apk(
            package_name=table.str("package_name", project.id, pattern=re.compile(r"[a-z0-9][a-z0-9+_.-]*")),
            release=table.str("release", "0", pattern=re.compile(r"[0-9]+")),
            stage=table.str("stage", pattern=SAFE_IDENTIFIER),
            depends=table.str_list("depends"),
            repository=self.repository(table, ApkRepository, "alpine", history=("bucket",)),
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

    def artifacts(self, table, project, build, sections):
        """One file per declared format and platform, the install script, and [artifacts.<name>] files.

        sections holds the parsed [deb], [rpm], [apk], and the declared [archive], [appimage],
        and [install_script]. Each becomes a name release.toml may use.
        """
        artifacts = {}
        version = project.version
        deb, rpm, apk = sections.get("deb"), sections.get("rpm"), sections.get("apk")
        names = (version, project.id, deb and deb.package_name, rpm and rpm.package_name, rpm and rpm.release,
                 apk and apk.package_name, apk and apk.release)
        if not any(value is _INVALID for value in names):
            for arch in build.archs:
                files = {
                    "deb": deb and f"{deb.package_name}_{version}_{arch.deb}.deb",
                    "rpm": rpm and f"{rpm.package_name}-{version.replace('-', '.')}-{rpm.release}.{arch.rpm}.rpm",
                    "apk": apk and f"{apk.package_name}-{apk_version(version, apk.release)}.{arch.rpm}.apk",
                    "archive": f"{project.id}_{version}_linux_{arch.deb}.tar.gz",
                    "appimage": f"{project.id}-{version}-{arch.rpm}.AppImage",
                }
                for section, file in files.items():
                    if sections.get(section):
                        artifact_id = f"{section}.{arch.deb}"
                        artifacts[artifact_id] = Artifact(artifact_id, file, format=PLATFORM_SECTIONS[section], arch=arch)
            if sections.get(INSTALL_SCRIPT):
                artifacts[INSTALL_SCRIPT] = Artifact(INSTALL_SCRIPT, f"{project.id}-install.sh", format="install")
        for section in PLATFORM_SECTIONS:
            ids = tuple(artifact_id for artifact_id in artifacts if artifact_id.startswith(f"{section}."))
            if sections.get(section):
                self.names[section] = ids
                self.names.update({artifact_id: (artifact_id,) for artifact_id in ids})
        if INSTALL_SCRIPT in artifacts:
            self.names[INSTALL_SCRIPT] = (INSTALL_SCRIPT,)
        if table is None:
            return artifacts
        files = {artifact.file for artifact in artifacts.values()}
        reserved = (*PLATFORM_SECTIONS, INSTALL_SCRIPT, "tar")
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
                self.problems.append(f"{label}: names starting with {', '.join(reserved)} are reserved")
                continue
            entry = _Table(value, label, self.problems, self.defaults)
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
            self.names[artifact_id] = (artifact_id,)
            entry.close()
        return artifacts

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

    def install_script(self, table):
        archives = self.names.get("archive", ())
        if table.has("from") and not archives:
            table.read.add("from")
            return InstallScript(download_from=table.fail("from", "downloads the archive; add [archive]"))
        return InstallScript(download_from=self.source(table, archives, required=False))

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
        self.moved_image(table, "srcinfo_helper_image", "aur")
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
                download_from=self.source(entry, AUR_ARCHIVES) if kind == "bin" else None,
            ))
            entry.close()
        if not packages and not any(key in moved for key in table.data):
            table.fail("source", "add [aur.source], [aur.git], or [aur.bin]")
        aur = Aur(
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
            table.fail("archives", "required: { macos_amd64 = NAME, macos_arm64 = NAME, linux = NAME, ... }")
        else:
            renamed = {"x86_64": "macos_amd64", "arm64": "macos_arm64", "universal": "macos"}
            keys = {}
            for key in entries.data:
                name = entries.str(key, _REQUIRED)
                if key in renamed:
                    entries.fail(key, f"renamed to {renamed[key]}")
                elif key not in (*HOMEBREW_ARCHIVES, "linux"):
                    entries.fail(key, f"must be one of: {', '.join((*HOMEBREW_ARCHIVES, 'linux'))}")
                elif isinstance(name, str):
                    ids = self.resolve(entries, key, [name])
                    if key == "linux":
                        arches = {artifacts[artifact_id].arch: artifact_id for artifact_id in ids}
                        if not ids:
                            continue
                        if None in arches or len(arches) != len(ids):
                            entries.fail(key, f"{name!r} must name one file per platform, such as archive")
                            continue
                        keys.update({f"linux_{arch.deb}": artifact_id for arch, artifact_id in arches.items()})
                    elif len(ids) > 1:
                        entries.fail(key, f"{name!r} names {len(ids)} files; name one, such as {ids[0]!r}")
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
        binary = self.relative(table, "binary", project_id)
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


def _check_uses(problems, uses, stores):
    """Each from names a store that exists and publishes what its channel downloads."""
    for key, name, needs in uses:
        store = stores.get(name)
        if store is None:
            problems.append(f"{key}: {name} requires a [{name}] section")
            continue
        missing = [artifact_id for artifact_id in needs if artifact_id not in store.artifacts]
        if missing:
            problems.append(f"{key}: [{name}] artifacts must include {', '.join(_names(missing))}")


def _names(ids):
    """Artifact IDs as release.toml names them: archive for every archive.<arch>, else the ID."""
    sections = []
    for artifact_id in ids:
        section = artifact_id.split(".", 1)[0] if "." in artifact_id else artifact_id
        if section in PLATFORM_SECTIONS and section not in sections:
            sections.append(section)
        elif section not in PLATFORM_SECTIONS:
            sections.append(artifact_id)
    return sections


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


REMOVED_SECTIONS = {
    "release": "release.artifacts: replaced by [artifacts.<name>] and [bucket] or [github] artifacts",
    "hosting": "hosting: replaced by [bucket] url, origin, label, prefix and [deb.repository], "
    "[rpm.repository], [apk.repository]",
    "direct": "direct: moved to [bucket] artifacts",
    "downloads": "downloads: removed; set from in [aur.bin], [homebrew], and [install_script]",
    "install": "install: replaced by [install_script]",
}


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
    builds = any(top.has(name) for name in PLATFORM_SECTIONS)
    build = section("build", parser.build, builds) or parser.build(_Table({}, "build", problems, defaults), builds)
    package = parser.package(top, project.id)
    deb = section("deb", parser.deb, project.id)
    rpm = section("rpm", parser.rpm, project.id)
    apk = section("apk", parser.apk, project)
    declared = {"deb": deb, "rpm": rpm, "apk": apk, "appimage": package.appimage}
    for name in ("archive", INSTALL_SCRIPT):
        table = top.table(name)
        declared[name] = table
    artifacts = parser.artifacts(top.table("artifacts"), project, build, declared)
    archive = declared["archive"]
    if archive is not None:
        archive.close()
    install_table = declared[INSTALL_SCRIPT]
    install_script = install_table and parser.install_script(install_table)
    if install_table is not None:
        install_table.close()
    bucket = section("bucket", parser.bucket, project, any(s and s.repository for s in (deb, rpm, apk)))
    github = section("github", parser.github, project)
    helper_images = parser.helper_images(top.table("helper_images"))
    aur = section("aur", parser.aur, project)
    homebrew = section("homebrew", parser.homebrew, project.id, artifacts)
    docker = section("docker", parser.docker, build)
    top.close()

    repositories = [(name, section, section.repository) for name, section in (("apt", deb), ("rpm", rpm), ("apk", apk))
                    if section and section.repository]
    for name, format_section, repository in repositories:
        if repository.history == "github":
            format = {"apt": "deb", "rpm": "rpm"}[name]
            parser.uses.append((f"{format}.repository.history", "github", parser.names.get(format, ())))
    _check_uses(problems, parser.uses, {"bucket": bucket, "github": github})

    if install_script and not repositories and install_script.download_from is None:
        problems.append("install_script: needs a [<format>.repository] or from = bucket or github with [archive]")
    for name, needed in (("apt", deb), ("rpm", rpm), ("aur", aur)):
        if needed and getattr(helper_images, name) is None:
            problems.append(f"helper_images.{name}: required; this yesb version names no default image")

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
        bucket=bucket,
        github=github,
        helper_images=helper_images,
        aur=aur,
        homebrew=homebrew,
        docker=docker,
        install_script=install_script,
    )
