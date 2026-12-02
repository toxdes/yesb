"""Publish targets in dependency order."""

from collections.abc import Callable
from dataclasses import dataclass

from yesb.config import Config
from yesb.publish import apt, aur, direct, docker, homebrew, rpm
from yesb.publish.repository import Mode


@dataclass(frozen=True)
class Options:
    dry_run: bool = False
    allow_unsigned: bool = False


@dataclass(frozen=True)
class Target:
    name: str
    configured: Callable[[Config], bool]
    publish: Callable[[Config, Options], None]
    supports_dry_run: bool


def _repository(module):
    def publish(config, options):
        mode = Mode.DRY_RUN if options.dry_run else Mode.PUBLISH
        module.publish(config, mode, allow_unsigned=options.allow_unsigned)

    return publish


# Direct downloads precede AUR and Homebrew, whose recipes point at them.
TARGETS = (
    Target("direct", lambda config: bool(config.artifacts), lambda config, _: direct.publish(config), False),
    Target(
        "apt", lambda config: config.deb is not None and config.deb.helper_image is not None, _repository(apt), True
    ),
    Target(
        "rpm", lambda config: config.rpm is not None and config.rpm.helper_image is not None, _repository(rpm), True
    ),
    Target(
        "docker",
        lambda config: config.docker is not None,
        lambda config, options: docker.publish(config, dry_run=options.dry_run),
        True,
    ),
    Target("aur", lambda config: config.aur is not None, lambda config, _: aur.publish(config), False),
    Target("homebrew", lambda config: config.homebrew is not None, lambda config, _: homebrew.publish(config), False),
)
TARGET_NAMES = tuple(target.name for target in TARGETS)
