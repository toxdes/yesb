"""yesb command line."""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

from yesb import __version__, ci, init
from yesb.apk import KEY_ENV as APK_KEY_ENV
from yesb.apk import signer_from_env as apk_signer
from yesb.build import build
from yesb.config import ConfigError, load_config, resolved_toml
from yesb.config.model import Arch
from yesb.env import load_env_file
from yesb.lint import lint, unaccepted
from yesb.process import check_tools, require_buildx
from yesb.publish import TARGET_NAMES, TARGETS, apk, apt, execute, rpm
from yesb.signing import signer_from_env as gpg_signer


def _config(args):
    return load_config(Path(args.directory) / "release.toml")


def _check(args):
    """Fail on what would stop a build or publish; warn about keys CI may set instead."""
    config = _config(args)
    configured = [target.name for target in TARGETS if target.configured(config)]
    repositories = [name for name in config.repositories if name in ("apt", "rpm")]
    tools = {"docker"}
    if config.having("rpm") or repositories:
        tools.add("gpg")
    if config.having("aur"):
        tools |= {"git", "ssh"}
    if config.having("homebrew"):
        tools.add("git")
    if config.having("apk"):
        tools.add("openssl")
    check_tools(*sorted(tools))
    platforms = {*config.build.archs, *(config.docker.archs if config.docker else ())}
    require_buildx([arch for arch in Arch if arch in platforms])
    unsigned = [what for what, on in (("RPMs", config.having("rpm")), ("repositories", repositories)) if on]
    if unsigned and gpg_signer() is None:
        print(f"warning: GPG_KEY_ID is unset: {' and '.join(unsigned)} are unsigned", file=sys.stderr)
    if config.having("apk") and apk_signer(config.origin) is None:
        print(f"warning: {APK_KEY_ENV} is unset: apks are unsigned and cannot be published", file=sys.stderr)
    print(f"{config.project.id} {config.project.version}: ok")
    print(f"targets: {' '.join(configured) or '(none)'}")
    if config.github:
        for name, repository in config.repositories.items():
            if name != "apk" and repository.history is None:
                print(f'hint: [repositories.{name}] history = "github" keeps earlier versions installable')


def _build(args):
    build(_config(args))


def _lint(args):
    config = _config(args)
    findings, tools = lint(config)
    if not tools:
        raise RuntimeError("nothing to lint: add [deb], [rpm], or [aur]")
    remaining, unused = unaccepted(findings, config.lint_overrides, tools)
    for finding in remaining:
        print(finding)
    for override in unused:
        print(f"lint.overrides: unused: {override.tool} {override.tag}")
    if remaining or unused:
        return 1
    print(f"{' '.join(sorted(tools))}: clean")


def _selected(args, config):
    if bool(args.targets) == args.all:
        args.parser.error("specify TARGET... or --all")
    selected = [
        target for target in TARGETS if (target.configured(config) if args.all else target.name in args.targets)
    ]
    unconfigured = [target.name for target in selected if not target.configured(config)]
    if unconfigured:
        raise RuntimeError(f"not configured in release.toml: {' '.join(unconfigured)}")
    return selected


def _plan(args):
    config = _config(args)
    plans = execute(
        config, _selected(args, config), publish=False, allow_unsigned=args.allow_unsigned, verbose=args.verbose
    )
    if any(plan.blockers for plan in plans):
        return 1
    return 2 if any(plan.changed for plan in plans) else 0


def _publish(args):
    config = _config(args)
    execute(config, _selected(args, config), publish=True, allow_unsigned=args.allow_unsigned, verbose=args.verbose)


def _ci_init(args):
    path, names, known_hosts = ci.init(_config(args), force=args.force)
    print(f"wrote {path}")
    if names:
        print("set these repository secrets (Settings > Secrets and variables > Actions):")
        for name in names:
            print(f"  {name}" + (f"  (optional: {ci.OPTIONAL[name]})" if name in ci.OPTIONAL else ""))
    if known_hosts:
        print("pinned these SSH host keys; check them against the host's published fingerprints:")
        print("".join(f"  {line}\n" for line in known_hosts), end="")


def _init(args):
    given = {}
    for question in init.QUESTIONS:
        value = getattr(args, question.key)
        if value is not None:
            given[question.key] = [item for item in value.split(",") if item] if question.key in init.LISTS else value
    try:
        return init.run(Path(args.directory), given, yes=args.yes, force=args.force)
    except (KeyboardInterrupt, EOFError):
        print("\naborted: nothing written")
        return 130


def _show_config(args):
    print(resolved_toml(Path(args.directory) / "release.toml"), end="")


def _serve(args):
    module = {"apt": apt, "rpm": rpm, "apk": apk}[args.repository]
    with tempfile.TemporaryDirectory(prefix=f"yesb-serve-{args.repository}-") as workdir:
        module.serve_repository(_config(args), Path(workdir), args.port)


def parser():
    root = argparse.ArgumentParser(prog="yesb", description="Build and publish application releases.")
    root.add_argument("-V", "--version", action="version", version=f"yesb {__version__}")
    root.add_argument("-C", dest="directory", metavar="DIR", default=".", help="project directory (default: .)")
    root.add_argument("--env", metavar="FILE", help="load KEY=VALUE variables; set variables win")
    commands = root.add_subparsers(dest="command", required=True, metavar="COMMAND")

    command = commands.add_parser("init", help="write release.toml from a few questions")
    command.add_argument("-y", "--yes", action="store_true", help="ask nothing; use flags and defaults")
    command.add_argument("--force", action="store_true", help="replace an existing release.toml")
    for question in init.QUESTIONS:
        command.add_argument(f"--{question.key.replace('_', '-')}", metavar="VALUE", help=question.flag_help)
    command.set_defaults(handler=_init)

    command = commands.add_parser("check", help="validate release.toml, tools, build platforms, and signing keys")
    command.set_defaults(handler=_check)

    command = commands.add_parser("config", help="print release.toml with every default written in")
    command.set_defaults(handler=_show_config)

    command = commands.add_parser("build", help="build packages and artifacts into the output directory")
    command.set_defaults(handler=_build)

    command = commands.add_parser("lint", help="lint built packages and AUR recipes; exit 1 on any finding")
    command.set_defaults(handler=_lint)

    for name, help, handler in (
        ("plan", "show what publishing would change; exit 2 when it would change something", _plan),
        ("publish", "publish targets, printing each object as it lands", _publish),
    ):
        command = commands.add_parser(
            name, help=help, epilog=f"targets, in publication order: {' '.join(TARGET_NAMES)}"
        )
        command.add_argument("targets", nargs="*", metavar="TARGET", choices=TARGET_NAMES, help="target name")
        command.add_argument("--all", action="store_true", help="every configured target")
        command.add_argument("--allow-unsigned", action="store_true", help="allow repositories without signatures")
        command.add_argument("-v", "--verbose", action="store_true", help="also list unchanged objects")
        command.set_defaults(handler=handler, parser=command)

    ci_command = commands.add_parser("ci", help="generate CI configuration")
    ci_actions = ci_command.add_subparsers(dest="action", required=True, metavar="ACTION")
    command = ci_actions.add_parser("init", help=f"write {ci.WORKFLOW}, a GitHub Actions release workflow")
    command.add_argument("--force", action="store_true", help="replace an existing workflow")
    command.set_defaults(handler=_ci_init)

    command = commands.add_parser("serve", help="serve a repository locally for install tests")
    command.add_argument("repository", choices=("apt", "rpm", "apk"))
    command.add_argument("--port", type=int, help="port on localhost (default: first free from 8080)")
    command.set_defaults(handler=_serve)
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
