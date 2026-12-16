"""Generate a GitHub Actions workflow that runs build, lint, and publish like a local release."""

import re
import shlex
import subprocess

from yesb import __version__
from yesb.config.model import Arch
from yesb.publish import aur

WORKFLOW = ".github/workflows/release.yml"
UV_VERSION = "0.13.13"
ACTIONS = {
    "checkout": "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1  # v7.0.1",
    "qemu": "docker/setup-qemu-action@99012661954931238ded8c8b007157a8430204e1  # v4.4.0",
    "buildx": "docker/setup-buildx-action@f87e5991a6d7451dcb8d9637bfbc97413f497069  # v4.4.1",
    "uv": "astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951  # v10.4.2",
}
STORAGE = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_ENDPOINT_URL", "AWS_BUCKET", "AWS_REGION")
# Secrets a project may leave unset; the job then sees an empty value.
OPTIONAL = {
    "AWS_ENDPOINT_URL": "unset for AWS S3, which finds it from AWS_REGION",
    "AWS_REGION": "unset for R2; required for AWS S3",
}


def ssh_hosts(config):
    """Hosts that publishing pushes to over SSH."""
    hosts = []
    if config.having("aur"):
        hosts.append(aur.HOST)
    for package in config.having("homebrew"):
        match = re.fullmatch(r"(?:ssh://)?[^@/]+@([^:/]+)[:/].*", package.homebrew.remote)
        if match and match.group(1) not in hosts:
            hosts.append(match.group(1))
    return hosts


def secrets(config):
    """Repository secrets the workflow reads, in the order a project sets them."""
    names = []
    repositories = list(config.repositories)
    if (config.bucket and config.bucket.artifacts) or repositories:
        names += STORAGE
    if config.having("rpm") or {"apt", "rpm"} & set(repositories):
        names += ["GPG_PRIVATE_KEY", "GPG_KEY_ID", "GPG_PASSPHRASE"]
    if config.having("apk"):
        names.append("APK_PRIVATE_KEY")
    if ssh_hosts(config):
        names.append("SSH_PRIVATE_KEY")
    if config.docker:
        names += ["DOCKER_USERNAME", "DOCKER_PASSWORD"]
    return names


def keyscan(host):
    """The host's public keys, recorded once so CI never trusts a key on first use."""
    result = subprocess.run(["ssh-keyscan", "-t", "ed25519,rsa", host], capture_output=True, text=True, check=False)
    lines = sorted(line for line in result.stdout.splitlines() if line and not line.startswith("#"))
    if not lines:
        raise RuntimeError(f"ssh-keyscan returned no keys for {host}")
    return lines


def _env(names, extra=""):
    """An env block mapping each name to its secret, or nothing."""
    lines = extra + "".join(f"          {name}: ${{{{ secrets.{name} }}}}\n" for name in names)
    return f"        env:\n{lines}" if lines else ""


def workflow(config, known_hosts):
    """The workflow text. known_hosts holds the pinned SSH host keys for ssh_hosts(config)."""
    yesb = f"uvx yesb@{__version__}"
    platforms = set(config.build.archs) | set(config.docker.archs if config.docker else ())
    names = secrets(config)
    trigger = "  workflow_dispatch:\n"
    if config.github:
        trigger += f'  push:\n    tags: ["{config.github.tag_template.replace("{version}", "*")}"]\n'
    steps = [f"      - uses: {ACTIONS['checkout']}\n        with:\n          persist-credentials: false\n"]
    if platforms - {Arch.AMD64}:
        steps.append(f"      - uses: {ACTIONS['qemu']}\n")
    steps.append(f"      - uses: {ACTIONS['buildx']}\n")
    steps.append(f'      - uses: {ACTIONS["uv"]}\n        with:\n          version: "{UV_VERSION}"\n')
    if "GPG_PRIVATE_KEY" in names:
        steps.append(
            "      - name: Import the signing key\n"
            + _env(["GPG_PRIVATE_KEY"])
            + "        run: printf '%s\\n' \"$GPG_PRIVATE_KEY\" | gpg --batch --import\n"
        )
    if "APK_PRIVATE_KEY" in names:
        steps.append(
            "      - name: Write the apk signing key\n"
            + _env(["APK_PRIVATE_KEY"])
            + "        run: |\n"
            '          key="$RUNNER_TEMP/apk.rsa"\n'
            "          (umask 077 && printf '%s\\n' \"$APK_PRIVATE_KEY\" > \"$key\")\n"
            '          echo "APK_PRIVATE_KEY_FILE=$key" >> "$GITHUB_ENV"\n'
        )
    if known_hosts:
        hosts = "".join(f"          {line}\n" for line in known_hosts)
        steps.append(
            "      - name: Load the SSH key\n" + _env(["SSH_PRIVATE_KEY"]) + "        run: |\n"
            "          mkdir -p ~/.ssh && chmod 700 ~/.ssh\n"
            "          cat > ~/.ssh/known_hosts <<'EOF'\n"
            f"{hosts}"
            "          EOF\n"
            '          eval "$(ssh-agent -s)"\n'
            "          printf '%s\\n' \"$SSH_PRIVATE_KEY\" | ssh-add -\n"
            '          echo "SSH_AUTH_SOCK=$SSH_AUTH_SOCK" >> "$GITHUB_ENV"\n'
        )
    if config.having("aur") or config.having("homebrew"):
        maintainers = [package.aur.maintainer for package in config.having("aur")]
        identity = re.fullmatch(r"(.+?) *<([^<>]+)>", next(iter(maintainers), None) or config.project.maintainer or "")
        if identity is None:
            raise RuntimeError(
                "project.maintainer: required as 'Name <email>' for the commits CI pushes to AUR or Homebrew"
            )
        steps.append(
            "      - name: Set the commit identity\n"
            "        run: |\n"
            f"          git config --global user.name {shlex.quote(identity.group(1))}\n"
            f"          git config --global user.email {shlex.quote(identity.group(2))}\n"
        )
    if config.docker:
        registry = config.docker.image.split("/")[0] if "." in config.docker.image.split("/")[0] else "docker.io"
        steps.append(
            "      - name: Log in to the registry\n"
            + _env(["DOCKER_USERNAME", "DOCKER_PASSWORD"])
            + "        run: printf '%s' \"$DOCKER_PASSWORD\" |"
            + f' docker login {registry} -u "$DOCKER_USERNAME" --password-stdin\n'
        )
    signing = [name for name in ("GPG_KEY_ID", "GPG_PASSPHRASE") if name in names]
    steps.append(f"      - run: {yesb} build\n" + _env(signing))
    if config.having("deb") or config.having("rpm") or config.having("aur"):
        # lint trusts GPG_KEY_ID's key, or rpmlint reports signed RPMs as unknown-key.
        steps.append(f"      - run: {yesb} lint\n" + _env([name for name in ("GPG_KEY_ID",) if name in names]))
    publish = [
        name
        for name in names
        if name not in ("GPG_PRIVATE_KEY", "APK_PRIVATE_KEY", "SSH_PRIVATE_KEY", "DOCKER_USERNAME", "DOCKER_PASSWORD")
    ]
    github = "          GH_TOKEN: ${{ github.token }}\n" if config.github else ""
    steps.append(f"      - run: {yesb} publish --all\n" + _env(publish, github))
    return (
        "# Generated by `yesb ci init`; Yesb does not read it, so edit freely.\n"
        "name: Release\n\n"
        f"on:\n{trigger}\n"
        f"permissions:\n  contents: {'write' if config.github else 'read'}\n\n"
        "concurrency:\n  group: release\n  cancel-in-progress: false\n\n"
        "jobs:\n  release:\n    runs-on: ubuntu-24.04\n    steps:\n" + "".join(steps)
    )


def init(config, *, force=False, scan=keyscan):
    """Write the workflow and return the secrets the project must set."""
    path = config.root / WORKFLOW
    if path.exists() and not force:
        raise RuntimeError(f"{WORKFLOW} exists; pass --force to replace it")
    known_hosts = [line for host in ssh_hosts(config) for line in scan(host)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(workflow(config, known_hosts))
    return path, secrets(config), known_hosts
