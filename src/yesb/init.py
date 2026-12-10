"""yesb init: ask what to publish, then write release.toml.

Answers come from flags, then the prompts. Defaults come from git, LICENSE,
and an existing release.toml. Nothing is written until every answer is in.
"""

import re
import shlex
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

from yesb import __version__, prompt
from yesb.config.parse import DOCKER_IMAGE, GITHUB_REPOSITORY, GITHUB_URL, PROJECT_VERSION, SAFE_IDENTIFIER

TARGETS = (
    ("apt", "apt repository"),
    ("rpm", "rpm repository"),
    ("apk", "Alpine apk repository"),
    ("aur", "AUR, a generated -bin package"),
    ("homebrew", "Homebrew"),
    ("github", "GitHub releases"),
    ("bucket", "downloads from the bucket"),
    ("docker", "Docker image"),
    ("install_script", "curl | sh install script"),
)
PLATFORMS = (("amd64", "amd64"), ("arm64", "arm64"))
LICENSE_FILES = ("LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING")
# SPDX IDs whose license text names them unambiguously.
LICENSES = (
    ("MIT", ("Permission is hereby granted, free of charge",)),
    ("Apache-2.0", ("Apache License", "Version 2.0, January 2004")),
    ("MPL-2.0", ("Mozilla Public License Version 2.0",)),
    ("ISC", ("ISC License",)),
)
SKIP_STAGE = ""
INITIAL_VERSION = "0.1.0"


@dataclass(frozen=True)
class Question:
    key: str
    text: str
    flag_help: str


QUESTIONS = (
    Question("id", "Project ID", "package and file name"),
    Question("description", "Description", "one line"),
    Question("license", "License (SPDX)", "such as MIT"),
    Question("maintainer", "Maintainer", "Name <email>"),
    Question("repository", "Repository URL", "https:// URL"),
    Question("version_file", "Version file", "path holding the version"),
    Question("targets", "Publish to", "comma-separated: " + ",".join(key for key, _ in TARGETS)),
    Question("platforms", "Platforms", "comma-separated: amd64,arm64"),
    Question("packages_url", "Bucket URL (apt, rpm, apk, downloads)", "https:// URL that serves the bucket"),
    Question("github", "GitHub repository", "<owner>/<repo>"),
    Question("tap", "Homebrew tap", "<owner>/tap"),
    Question("image", "Docker image", "such as docker.io/<owner>/<app_name>, no tag"),
    Question("stage", "Dockerfile stage that builds the app", "stage name"),
    Question("binary", "Binary path in that stage", "absolute path"),
)
LISTS = {"targets", "platforms"}


def git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else ""


def https_url(remote):
    """The web URL of a git remote: git@github.com:o/r.git is https://github.com/o/r."""
    match = re.fullmatch(r"(?:ssh://)?[^@/\s]+@([^:/\s]+)[:/](.+?)(?:\.git)?/?", remote)
    if match:
        return f"https://{match.group(1)}/{match.group(2)}"
    match = re.fullmatch(r"(https://.+?)(?:\.git)?/?", remote)
    return match.group(1) if match else ""


def license_file(root):
    return next((name for name in LICENSE_FILES if (root / name).is_file()), None)


def spdx(text):
    return next((name for name, phrases in LICENSES if all(phrase in text for phrase in phrases)), "")


def stage_name(line):
    match = re.search(r"\sAS\s+(\S+)\s*$", line, re.IGNORECASE)
    return match and match.group(1)


def stages(dockerfile):
    """Named stages, whether the last stage starts FROM scratch, and the last stage's name or None."""
    froms = re.findall(r"^\s*FROM\s+(.+)$", dockerfile, flags=re.IGNORECASE | re.MULTILINE)
    names = [name for line in froms if (name := stage_name(line))]
    last_scratch = bool(froms) and froms[-1].split()[0].lower() == "scratch"
    return names, last_scratch, froms and stage_name(froms[-1])


def package_stage(root, answers):
    """The stage holding the files to install: a named last FROM scratch stage, else one named after the project."""
    dockerfile = root / "Dockerfile"
    if not answers.get("stage") and dockerfile.is_file():
        _, last_scratch, last = stages(dockerfile.read_text())
        if last_scratch and last:
            return last
    return answers["id"]


def existing(root):
    """Answers an existing release.toml holds, read loosely so an outdated file still helps."""
    try:
        data = tomllib.loads((root / "release.toml").read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    project = data.get("project") if isinstance(data.get("project"), dict) else {}
    found = {key: project[key] for key in ("id", "license", "maintainer", "version_file") if key in project}
    found["repository"] = project.get("repository") or project.get("homepage") or ""
    platforms = data.get("build", {}).get("platforms") if isinstance(data.get("build"), dict) else None
    if isinstance(platforms, list):
        found["platforms"] = [platform.removeprefix("linux/") for platform in platforms]
    def table(*keys):
        value = data
        for key in keys:
            value = value.get(key) if isinstance(value, dict) else None
        return value if isinstance(value, dict) else None

    bucket = table("bucket") or {}
    package = table("packages", project.get("id")) or {}
    description = package.get("description", project.get("description"))
    if isinstance(description, str):
        found["description"] = description
    targets = [
        key
        for key, present in (
            ("apt", table("repositories", "apt")),
            ("rpm", table("repositories", "rpm")),
            ("apk", table("repositories", "apk")),
            ("aur", package.get("aur")),
            ("homebrew", package.get("homebrew")),
            ("github", table("github")),
            ("bucket", bucket.get("artifacts")),
            ("docker", table("docker")),
            ("install_script", package.get("install_script")),
        )
        if present is not None and present != []
    ]
    found["targets"] = targets
    for key, section, field in (
        ("packages_url", bucket, "url"),
        ("tap", package.get("homebrew", {}), "tap"),
        ("image", data.get("docker", {}), "image"),
        ("github", data.get("github", {}), "repository"),
    ):
        if isinstance(section, dict) and isinstance(section.get(field), str):
            found[key] = section[field]
    return {key: value for key, value in found.items() if isinstance(value, (str, list))}


def defaults(root):
    """Prefilled answers: an existing release.toml first, then git and the license file."""
    name = git(root, "config", "user.name")
    email = git(root, "config", "user.email")
    repository = https_url(git(root, "remote", "get-url", "origin"))
    license_name = license_file(root)
    found = {
        "id": re.sub(r"[^a-z0-9+_.-]+", "-", root.resolve().name.lower()).strip("-.") or "app",
        "description": "",
        "license": spdx((root / license_name).read_text(errors="replace")) if license_name else "",
        "maintainer": f"{name} <{email}>" if name and email else "",
        "repository": repository,
        "version_file": "VERSION",
        "targets": ["github"] if GITHUB_URL.fullmatch(repository) else [],
        "platforms": ["amd64", "arm64"],
        "packages_url": "",
        "tap": "",
        "image": "",
        "stage": SKIP_STAGE,
        "binary": "",
    }
    found.update(existing(root))
    return found


def owner(answers):
    match = GITHUB_URL.fullmatch(answers.get("repository", ""))
    return match.group(1).split("/")[0] if match else ""


def default(key, answers, prefilled):
    """The default for key, which may follow from earlier answers."""
    if prefilled.get(key):
        return prefilled[key]
    if key == "github":
        match = GITHUB_URL.fullmatch(answers.get("repository", ""))
        return match.group(1) if match else ""
    if key == "tap" and owner(answers):
        return f"{owner(answers)}/tap"
    if key == "image" and owner(answers):
        return f"docker.io/{owner(answers).lower()}/{answers['id']}"
    return prefilled.get(key, "")


def relevant(key, answers, root):
    targets = set(answers.get("targets", ()))
    if key == "packages_url":
        return bool(targets & {"apt", "rpm", "apk", "bucket"})
    if key == "github":
        return "github" in targets and not GITHUB_URL.fullmatch(answers.get("repository", ""))
    if key == "tap":
        return "homebrew" in targets
    if key == "image":
        return "docker" in targets
    if key == "stage":
        dockerfile = root / "Dockerfile"
        if not dockerfile.is_file():
            return False
        names, last_scratch, _ = stages(dockerfile.read_text())
        return bool(names) and not last_scratch
    if key == "binary":
        return bool(answers.get("stage"))
    return True


def problem(key, value, answers, root):
    """Why value is not a valid answer for key, or None."""
    if key == "id" and not SAFE_IDENTIFIER.fullmatch(value):
        return "use letters, digits, '+', '_', '.', and '-'; start with a letter or digit"
    if key in ("description", "license") and not value.strip():
        return "required"
    if key == "maintainer" and not re.fullmatch(r"[^<>\n]+ <[^<>@\s]+@[^<>\s]+>", value):
        return "use Name <email>"
    if key in ("repository", "packages_url") and value and not re.fullmatch(r"https://\S+", value):
        return "use an https:// URL"
    if key == "packages_url" and not value:
        return "apt, rpm, apk, and bucket downloads are served from this URL"
    if key == "version_file":
        path = root / value
        if not value or Path(value).is_absolute() or ".." in Path(value).parts:
            return "use a path inside the project"
        if path.is_file():
            version = path.read_text().strip()
            if re.fullmatch(r"[vV][0-9].*", version):
                return f"{value} holds {version!r}: remove the v, [github].tag adds it"
            if not PROJECT_VERSION.fullmatch(version):
                return f"{value} holds {version!r}: use a version such as 1.2.3 or 1.2.3-rc1"
    if key == "targets":
        targets = set(value)
        if targets & {"aur", "homebrew"} and not targets & {"github", "bucket"}:
            return "AUR and Homebrew download from GitHub releases or the bucket: pick one"
        if "install_script" in targets and not targets & {"apt", "rpm", "apk", "github", "bucket"}:
            return "the install script installs from apt, rpm, apk, GitHub releases, or the bucket: pick one"
    if key == "platforms":
        if not value:
            return "pick at least one"
        if "aur" in answers.get("targets", ()) and set(value) != {"amd64", "arm64"}:
            return "the AUR -bin package needs amd64 and arm64"
    if key == "github" and not GITHUB_REPOSITORY.fullmatch(value):
        return "use <owner>/<repo>"
    if key == "tap" and not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value):
        return "use <owner>/tap"
    if key == "image" and (not DOCKER_IMAGE.fullmatch(value) or ":" in value.rsplit("/", 1)[-1]):
        return "use an image name without a tag, such as docker.io/<owner>/<app_name>"
    if key == "binary" and not value.startswith("/"):
        return "use the absolute path inside the stage"
    return None


def collect(root, given, ask):
    """Answer every relevant question: given flags first, then ask(question, default, check, answers)."""
    prefilled = defaults(root)
    answers = {}
    for question in QUESTIONS:
        key = question.key
        if not relevant(key, answers, root):
            continue

        def check(value, key=key):
            return problem(key, value, answers, root)

        if key in given:
            value = given[key]
            error = check(value)
            if error:
                raise RuntimeError(f"--{key.replace('_', '-')}: {error}")
        else:
            value = ask(question, default(key, answers, prefilled), check, answers)
        answers[key] = value
    return answers


def toml_string(value):
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def toml_list(values):
    return "[" + ", ".join(toml_string(value) for value in values) + "]"


def release_toml(answers, root):
    """release.toml for answers: what yesb builds, where files are published, where users install from."""
    targets, archs = set(answers["targets"]), answers["platforms"]
    name = answers["id"]
    package = f"packages.{name}"
    repositories = [target for target in ("apt", "rpm", "apk") if target in targets]
    formats = [{"apt": "deb", "rpm": "rpm", "apk": "apk"}[target] for target in repositories]
    stores = [store for store in ("bucket", "github") if store in targets]
    source = toml_string(stores[0]) if stores else None
    macos = ["macos"] if "homebrew" in targets else []
    script = ["install_script"] if "install_script" in targets and stores else []
    lines = [f"yesb = {toml_string(__version__)}", "", "[project]"]
    for key in ("id", "version_file", "maintainer"):
        lines.append(f"{key} = {toml_string(answers[key])}")
    if answers["repository"]:
        lines.append(f"repository = {toml_string(answers['repository'])}")
    lines.append(f"license = {toml_string(answers['license'])}")
    if license_file(root):
        lines.append(f"license_file = {toml_string(license_file(root))}")
    lines += ["", "[build]", f"platforms = {toml_list(f'linux/{arch}' for arch in archs)}"]

    built = [
        "",
        f"[{package}]",
        f"description = {toml_string(answers['description'])}",
        f"stage = {toml_string(package_stage(root, answers))}",
    ]
    for format in formats:
        built += ["", f"[{package}.{format}]"]
    if stores:
        built += ["", f"[{package}.archive]"]
    if macos:
        built += [
            "",
            "[artifacts.macos]",
            f'file = "{name}_{{version}}_darwin_universal.tar.gz"  # your macOS build writes this to dist/',
        ]

    published = []
    if repositories or "bucket" in targets:
        published += ["", "[bucket]", f"url = {toml_string(answers['packages_url'])}"]
        if repositories:
            published.append(f"origin = {toml_string(name)}")
        if "bucket" in targets:
            published.append(f"artifacts = {toml_list(['archive', *macos, *script])}")
    if "github" in targets:
        packages = [format for format in formats if format != "apk"]
        published += ["", "[github]"]
        if answers.get("github"):
            published.append(f"repository = {toml_string(answers['github'])}")
        published += ['tag = "v{version}"', f"artifacts = {toml_list([*packages, 'archive', *macos, *script])}"]

    channels = []
    for target in repositories:
        channels += ["", f"[repositories.{target}]", 'from = "bucket"']
    if "install_script" in targets:
        channels += ["", f"[{package}.install_script]"] + ([f"from = {source}"] if source else [])
    if "aur" in targets:
        channels += ["", f"[{package}.aur.bin]", f"from = {source}"]
    if "homebrew" in targets:
        channels += [
            "",
            f"[{package}.homebrew]",
            f"tap = {toml_string(answers['tap'])}",
            f"from = {source}",
            f"formula = {toml_string(name)}",
            "",
            f"[{package}.homebrew.archives]",
            'macos = "macos"',
        ]
        if set(archs) == {"amd64", "arm64"}:
            channels.append('linux = "archive"')
    if "docker" in targets:
        channels += ["", "[docker]", f"image = {toml_string(answers['image'])}"]
    for title, block in (("What yesb builds", built), ("Where files are published", published),
                         ("Where users install from", channels)):
        if block:
            lines += ["", f"# {title}", *block]
    return "\n".join(lines) + "\n"


def install_stage(answers):
    """The last Dockerfile stage: the files to install, at their installed paths."""
    stage = answers.get("stage") or "build"
    binary = answers.get("binary") or f"/app/{answers['id']}"
    return f"FROM scratch AS {answers['id']}\nCOPY --from={stage} {binary} /usr/bin/{answers['id']}\n"


def planned_files(root, answers):
    """Path -> new content for every file init writes."""
    files = {root / "release.toml": release_toml(answers, root)}
    version = root / answers["version_file"]
    if not version.exists():
        files[version] = INITIAL_VERSION + "\n"
    if answers.get("stage"):
        dockerfile = root / "Dockerfile"
        text = dockerfile.read_text()
        files[dockerfile] = text + ("" if text.endswith("\n") else "\n") + "\n" + install_stage(answers)
    return files


def command(answers):
    """The yesb init command that gives the same answers without prompts."""
    parts = ["yesb", "init", "--yes"]
    for question in QUESTIONS:
        if question.key in answers:
            value = answers[question.key]
            value = ",".join(value) if question.key in LISTS else value
            parts += [f"--{question.key.replace('_', '-')}", shlex.quote(value) if value else "''"]
    return " ".join(parts)


def next_steps(root, answers):
    targets = set(answers["targets"])
    steps = []
    dockerfile = root / "Dockerfile"
    _, ends_with_files, last = stages(dockerfile.read_text()) if dockerfile.is_file() else ([], False, None)
    if not answers.get("stage") and not ends_with_files:
        steps.append("end the Dockerfile with the files to install, for example:\n" + "".join(
            f"      {line}\n" for line in install_stage(answers).splitlines()
        ).rstrip("\n"))
    elif not answers.get("stage") and not last:
        steps.append(f"name the Dockerfile's last stage: FROM scratch AS {answers['id']}")
    if "docker" in targets and not (root / "Dockerfile.runtime").is_file():
        steps.append("write Dockerfile.runtime, the Dockerfile for the image")
    if "homebrew" in targets:
        steps.append("set [artifacts.macos] source to the archive your macOS build writes")
    if "apk" in targets:
        steps.append("create the apk signing key and set APK_PRIVATE_KEY_FILE to its path:\n"
                     "      openssl genrsa -out apk.rsa 4096")
    steps += ["yesb check", "yesb build"]
    if "github" in targets:
        steps.append("yesb ci init")
    return steps


def ask_terminal(root):
    """Ask on the terminal, with ASCII menus for lists and stages."""

    def ask(question, default, check, answers):
        if question.key in LISTS:
            options = TARGETS if question.key == "targets" else PLATFORMS
            return prompt.checkboxes(question.text, options, default, check)
        if question.key == "stage":
            names, _, _ = stages((root / "Dockerfile").read_text())
            options = [(name, name) for name in names] + [(SKIP_STAGE, "none, leave the Dockerfile as it is")]
            return prompt.choice(question.text, options, default or names[-1])
        return prompt.text(question.text, default, check)

    return ask


def accept_defaults(question, default, check, answers):
    """--yes: take the default, which must be valid."""
    error = check(default)
    if error:
        raise RuntimeError(f"--{question.key.replace('_', '-')}: {error}")
    return default


def lines(count):
    return f"{count} line" if count == 1 else f"{count} lines"


def write(files):
    """Write every file, each through a temporary file, so none is left half written."""
    staged = []
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.yesb-init")
        temporary.write_text(text)
        staged.append((temporary, path))
    for temporary, path in staged:
        temporary.replace(path)


def run(root, given, yes=False, force=False):
    """Ask, show what will be written, write it, and print the next steps."""
    if not root.is_dir():
        raise RuntimeError(f"not a directory: {root}")
    if (root / "release.toml").exists() and not force:
        if yes or not prompt.interactive():
            raise RuntimeError("release.toml exists: pass --force to replace it")
        print("release.toml exists. Its values are the defaults below.")
        if not prompt.confirm("Replace release.toml?", default=False):
            print("nothing written")
            return 0
    answers = collect(root, given, accept_defaults if yes else ask_terminal(root))
    files = planned_files(root, answers)
    print()
    for path, text in files.items():
        if not path.exists():
            change = f"new, {lines(len(text.splitlines()))}"
        elif path.name == "release.toml":
            change = f"replaced, {lines(len(text.splitlines()))}"
        else:
            change = f"{lines(len(text.splitlines()) - len(path.read_text().splitlines()))} added at the end"
        print(f"  {str(path.relative_to(root)):<16} {change}")
    if not yes and not prompt.confirm("Write these files?"):
        print("nothing written")
        return 0
    write(files)
    print("\nNext:")
    for step in next_steps(root, answers):
        print(f"  {step}")
    print(f"\nSame answers without prompts:\n  {command(answers)}")
    return 0
