"""Build and push the project's runtime image with Buildx."""

import re

from yesb.process import check_tools, git_revision, require_buildx, run

DOCKER_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


def docker_command(config, revision):
    docker = config.docker
    version = config.project.version
    build_args = {"VERSION": version, "GIT_SHA": revision, **docker.args}
    tags = [f"{docker.image}:{version}"]
    if docker.publish_latest:
        tags.append(f"{docker.image}:latest")
    command = ["docker", "buildx", "build", "--platform", ",".join(arch.platform for arch in docker.archs), "--pull"]
    for key, value in build_args.items():
        command += ["--build-arg", f"{key}={value}"]
    if docker.target:
        command += ["--target", docker.target]
    for tag in tags:
        command += ["--tag", tag]
    return [*command, "--push", "--progress=plain", "-f", str(docker.dockerfile), str(docker.context)]


def publish(config, *, dry_run=False):
    if config.docker is None:
        raise RuntimeError("docker: add a [docker] section")
    version = config.project.version
    if not DOCKER_TAG.fullmatch(version):
        raise RuntimeError(f"project version is not a valid Docker tag: {version}")
    check_tools("docker")
    command = docker_command(config, git_revision(config.docker.context))
    if dry_run:
        print("  $ " + " ".join(command))
        return
    require_buildx(config.docker.archs)
    print(f"\nPublishing Docker image for {', '.join(arch.platform for arch in config.docker.archs)} ...\n")
    run(command)
    print("Docker image published.")
