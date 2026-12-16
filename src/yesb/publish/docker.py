"""Build and push the project's runtime image with Buildx."""

import re
import subprocess

from yesb.plan import Change, Command, Plan
from yesb.process import check_tools, git_revision, require_buildx

DOCKER_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


def docker_tags(config):
    docker = config.docker
    tags = [f"{docker.image}:{config.project.version}"]
    if docker.publish_latest:
        tags.append(f"{docker.image}:latest")
    return tags


def docker_command(config, revision):
    docker = config.docker
    build_args = {"VERSION": config.project.version, "GIT_SHA": revision, **docker.args}
    tags = docker_tags(config)
    command = ["docker", "buildx", "build", "--platform", ",".join(arch.platform for arch in docker.archs), "--pull"]
    for key, value in build_args.items():
        command += ["--build-arg", f"{key}={value}"]
    if docker.target:
        command += ["--target", docker.target]
    for tag in tags:
        command += ["--tag", tag]
    return [*command, "--push", "--progress=plain", "-f", str(docker.dockerfile), str(docker.context)]


def published(tag):
    """Whether the registry already has this tag."""
    inspect = ["docker", "buildx", "imagetools", "inspect", tag]
    result = subprocess.run(inspect, capture_output=True, text=True, check=False)
    if result.returncode == 0:
        return True
    if result.stderr.strip().endswith(f"{tag}: not found"):
        return False
    raise RuntimeError(f"could not inspect {tag}: {result.stderr.strip() or 'Buildx failed'}")


def lock_key(config):
    return None


def plan(context):
    config = context.config
    if config.docker is None:
        raise RuntimeError("docker: add a [docker] section")
    version = config.project.version
    if not DOCKER_TAG.fullmatch(version):
        raise RuntimeError(f"project version is not a valid Docker tag: {version}")
    check_tools("docker")
    command = docker_command(config, git_revision(config.docker.context))
    tags = docker_tags(config)
    if published(tags[0]):
        change = Change.KEEP
    else:
        require_buildx(config.docker.archs)
        change = Change.ADD
    return Plan("docker", [Command(", ".join(tags), tuple(command), change)])
