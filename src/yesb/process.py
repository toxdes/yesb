"""External commands: echoing, tool checks, and Buildx readiness."""

import os
import shutil
import subprocess
import time


def run(command, **kwargs):
    """Print a command, then run it, failing on a nonzero exit."""
    print("  $ " + " ".join(str(part) for part in command))
    subprocess.run(command, check=True, **kwargs)


def check_tools(*tools):
    missing = [tool for tool in tools if shutil.which(tool) is None]
    if missing:
        raise RuntimeError(f"not found in PATH: {' '.join(missing)}")


def git_revision(directory):
    """Return the short HEAD revision, or "unknown" outside a Git checkout."""
    result = subprocess.run(
        ["git", "-C", str(directory), "rev-parse", "--short=8", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    revision = result.stdout.strip()
    return revision if result.returncode == 0 and revision else "unknown"


def require_buildx(archs):
    """Fail early unless Docker, Buildx, and every requested platform are usable."""
    try:
        subprocess.run(["docker", "version", "--format", "{{.Server.Version}}"], capture_output=True, check=True)
        subprocess.run(["docker", "buildx", "version"], capture_output=True, check=True)
        result = subprocess.run(
            ["docker", "buildx", "inspect", "--bootstrap"],
            capture_output=True,
            text=True,
            check=True,
        )
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or b"").strip()
        detail = detail.decode(errors="replace") if isinstance(detail, bytes) else detail
        raise RuntimeError(f"docker buildx is not ready: {detail.splitlines()[-1] if detail else error}") from None
    platform_line = next(
        (line.strip() for line in result.stdout.splitlines() if line.strip().startswith("Platforms:")),
        "",
    )
    available = {
        value.strip().rstrip("*") for value in platform_line.removeprefix("Platforms:").split(",") if value.strip()
    }
    missing = [
        arch.platform
        for arch in archs
        if arch.platform not in available and not any(value.startswith(arch.platform + "/") for value in available)
    ]
    if missing:
        raise RuntimeError(
            f"the buildx builder lacks {' '.join(missing)}; register QEMU with: "
            "docker run --privileged --rm tonistiigi/binfmt --install all"
        )


def release_time(directory):
    """Seconds since the epoch for package metadata: SOURCE_DATE_EPOCH, else the HEAD commit time, else now."""
    if os.environ.get("SOURCE_DATE_EPOCH"):
        return int(os.environ["SOURCE_DATE_EPOCH"])
    result = subprocess.run(
        ["git", "-C", str(directory), "log", "-1", "--format=%ct"], capture_output=True, text=True, check=False
    )
    return int(result.stdout) if result.returncode == 0 and result.stdout.strip().isdigit() else int(time.time())
