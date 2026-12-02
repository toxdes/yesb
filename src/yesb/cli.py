"""yesb command line."""

import argparse
import subprocess
import sys
from pathlib import Path

from yesb import __version__, cloudflare
from yesb.build import build
from yesb.config import ConfigError, load_config
from yesb.env import load_env_file
from yesb.process import check_tools
from yesb.publish import TARGET_NAMES, TARGETS, Options, apt, rpm
from yesb.publish.repository import Mode


def _config(args):
    return load_config(Path(args.directory) / "release.toml")


def _check(args):
    config = _config(args)
    configured = [target.name for target in TARGETS if target.configured(config)]
    tools = {"docker"}
    if config.aur:
        tools |= {"git", "ssh"}
    if config.homebrew:
        tools.add("git")
    check_tools(*sorted(tools))
    print(f"{config.project.id} {config.project.version}: ok")
    print(f"targets: {' '.join(configured) or '(none)'}")


def _build(args):
    build(_config(args), include_appimage=args.include_appimage)


def _publish(args):
    if bool(args.targets) == args.all:
        args.parser.error("specify TARGET... or --all")
    config = _config(args)
    selected = [
        target for target in TARGETS if (target.configured(config) if args.all else target.name in args.targets)
    ]
    unconfigured = [target.name for target in selected if not target.configured(config)]
    if unconfigured:
        raise RuntimeError(f"not configured in release.toml: {' '.join(unconfigured)}")
    if args.dry_run:
        unsupported = [target.name for target in selected if not target.supports_dry_run]
        if unsupported:
            raise RuntimeError(f"--dry-run is not supported by: {' '.join(unsupported)}")
    options = Options(dry_run=args.dry_run, allow_unsigned=args.allow_unsigned)
    for target in selected:
        print(f"\n== {target.name}")
        target.publish(config, options)


def _serve(args):
    module = {"apt": apt, "rpm": rpm}[args.repository]
    module.publish(_config(args), Mode.SERVE)


def _cache_purge(args):
    return 0 if cloudflare.purge(args.hostname, dry_run=args.dry_run) else 1


def _cache_ttl(args):
    return 0 if (cloudflare.set_ttl() if args.set else cloudflare.show_ttl()) else 1


def parser():
    root = argparse.ArgumentParser(prog="yesb", description="Build and publish application releases.")
    root.add_argument("-V", "--version", action="version", version=f"yesb {__version__}")
    root.add_argument("-C", dest="directory", metavar="DIR", default=".", help="project directory (default: .)")
    root.add_argument("--env", metavar="FILE", help="load KEY=VALUE variables; set variables win")
    commands = root.add_subparsers(dest="command", required=True, metavar="COMMAND")

    command = commands.add_parser("check", help="validate release.toml and required tools")
    command.set_defaults(handler=_check)

    command = commands.add_parser("build", help="build packages and artifacts into the output directory")
    command.add_argument("--include-appimage", action="store_true", help="also build AppImages")
    command.set_defaults(handler=_build)

    command = commands.add_parser(
        "publish",
        help="publish configured targets",
        epilog=f"targets, in publication order: {' '.join(TARGET_NAMES)}",
    )
    command.add_argument("targets", nargs="*", metavar="TARGET", choices=TARGET_NAMES, help="target to publish")
    command.add_argument("--all", action="store_true", help="publish every configured target")
    command.add_argument("--dry-run", action="store_true", help="prepare output; upload nothing")
    command.add_argument("--allow-unsigned", action="store_true", help="publish repositories without signatures")
    command.set_defaults(handler=_publish, parser=command)

    command = commands.add_parser("serve", help="serve a repository locally for install tests")
    command.add_argument("repository", choices=("apt", "rpm"))
    command.set_defaults(handler=_serve)

    cache = commands.add_parser("cache", help="manage the Cloudflare cache")
    actions = cache.add_subparsers(dest="action", required=True, metavar="ACTION")
    command = actions.add_parser("purge", help="purge one hostname")
    command.add_argument("hostname")
    command.add_argument("--dry-run", action="store_true", help="print the request; send nothing")
    command.set_defaults(handler=_cache_purge)
    command = actions.add_parser("ttl", help="show browser and edge cache TTLs")
    command.add_argument("--set", action="store_true", help="set TTLs from CF_BROWSER_TTL and CF_EDGE_TTL")
    command.set_defaults(handler=_cache_ttl)
    return root


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.env:
            load_env_file(args.env)
        return args.handler(args) or 0
    except ConfigError as error:
        for problem in error.problems:
            print(f"error: {error.path}: {problem}", file=sys.stderr)
    except (RuntimeError, subprocess.CalledProcessError) as error:
        print(f"error: {error}", file=sys.stderr)
    except KeyboardInterrupt:
        return 130
    return 1
