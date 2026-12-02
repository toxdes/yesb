"""Update the project formula in a Homebrew tap. Uploads no artifacts."""

import json
import re

from yesb.checksum import compute_hashes
from yesb.plan import Change, GitPush, Plan
from yesb.process import check_tools, run


def ruby_string(value):
    return json.dumps(value)


def formula_class_name(formula):
    return "".join(word[:1].upper() + word[1:] for word in re.findall(r"[a-z0-9]+", formula))


def find_archives(config):
    """Return (archive, path) pairs, failing when any archive is missing."""
    archives = [(archive, config.build.output_dir / archive.artifact.name) for archive in config.homebrew.archives]
    missing = [archive.artifact.name for archive, path in archives if not path.is_file()]
    if missing:
        raise RuntimeError(f"missing Homebrew archive(s): {', '.join(missing)}")
    return archives


def generate_formula(config, archives):
    homebrew, project = config.homebrew, config.project
    lines = [
        f"class {formula_class_name(homebrew.formula)} < Formula",
        f"  desc {ruby_string(project.description or project.name)}",
        f"  homepage {ruby_string(project.homepage or project.repository or '')}",
        f"  version {ruby_string(project.version)}",
    ]
    for archive, path in archives:
        url, checksum = ruby_string(archive.url), ruby_string(compute_hashes(path)[2])
        if archive.architecture == "universal":
            lines += [f"  url {url}", f"  sha256 {checksum}"]
        else:
            method = "on_intel" if archive.architecture == "x86_64" else "on_arm"
            lines += [f"  {method} do", f"    url {url}", f"    sha256 {checksum}", "  end"]
    lines += ["", "  def install", f"    bin.install {ruby_string(homebrew.binary)}"]
    lines += [f"    {asset.destination}.install {ruby_string(asset.source)}" for asset in homebrew.assets]
    lines += ["  end", "end", ""]
    return "\n".join(lines)


def lock_key(config):
    return None


def plan(context):
    config = context.config
    homebrew = config.homebrew
    if homebrew is None:
        raise RuntimeError("homebrew: add a [homebrew] section")
    check_tools("git")
    formula = generate_formula(config, find_archives(config))
    tap = context.workdir / "tap"
    run(["git", "clone", "--quiet", "--branch", homebrew.branch, "--", homebrew.remote, str(tap)])
    name = f"Formula/{homebrew.formula}.rb"
    current = tap / name
    if not current.exists():
        change = Change.ADD
    else:
        change = Change.KEEP if current.read_text() == formula else Change.CHANGE
    push = GitPush(
        f"{homebrew.tap}: {name}", tap, homebrew.branch, {name: formula}, f"Release {config.project.version}", change
    )
    return Plan("homebrew", [push])
