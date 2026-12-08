"""Publish targets in dependency order, and planning or publishing them."""

import tempfile
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from types import ModuleType

from yesb.config import Config
from yesb.plan import Context, apply, render
from yesb.publish import apk, apt, aur, bucket, docker, github, homebrew, rpm


@dataclass(frozen=True)
class Target:
    name: str
    configured: Callable[[Config], bool]
    module: ModuleType


# Download hosts precede AUR and Homebrew, whose recipes point at them.
TARGETS = (
    Target("bucket", lambda config: bool(config.bucket and config.bucket.artifacts), bucket),
    Target("github", lambda config: config.github is not None, github),
    Target("apt", lambda config: bool(config.deb and config.deb.repository), apt),
    Target("rpm", lambda config: bool(config.rpm and config.rpm.repository), rpm),
    Target("apk", lambda config: bool(config.apk and config.apk.repository), apk),
    Target("docker", lambda config: config.docker is not None, docker),
    Target("aur", lambda config: config.aur is not None, aur),
    Target("homebrew", lambda config: config.homebrew is not None, homebrew),
)
TARGET_NAMES = tuple(target.name for target in TARGETS)


def execute(config, targets, *, publish, allow_unsigned=False, verbose=False, bucket=None):
    """Plan each target, and apply it when publishing; return the plans.

    Publishing plans each target under its lock, immediately before applying
    it, so the plan reflects what earlier targets wrote.
    """
    plans = []
    for target in targets:
        with ExitStack() as stack:
            workdir = stack.enter_context(tempfile.TemporaryDirectory(prefix=f"yesb-{target.name}-"))
            context = Context(config, workdir, allow_unsigned=allow_unsigned, bucket=bucket)
            lock = target.module.lock_key(config) if publish else None
            if lock:
                stack.callback(context.bucket.lock(lock))
            plan = target.module.plan(context)
            plans.append(plan)
            if publish and not plan.blockers:
                print(plan.target, flush=True)
                if not apply(plan, context, verbose=verbose):
                    print("  (no changes)")
                continue
            print(render(plan, verbose=verbose), flush=True)
            if publish:
                apply(plan, context)
    return plans
