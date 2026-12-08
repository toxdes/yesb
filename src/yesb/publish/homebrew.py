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
    archives = config.homebrew.archives
    return list(zip(archives, config.output_paths(archive.artifact.id for archive in archives), strict=True))


def generate_formula(config, archives):
    homebrew, project = config.homebrew, config.project
    lines = [
        f"class {formula_class_name(homebrew.formula)} < Formula",
        f"  desc {ruby_string(project.description or project.name)}",
        f"  homepage {ruby_string(project.homepage or project.repository or '')}",
        f"  version {ruby_string(project.version)}",
    ]
    systems = sorted({archive.os for archive, _ in archives})
    if len(systems) == 1:
        lines.append(f"  depends_on :{systems[0]}")
    for system in systems:
        lines += ["", f"  on_{system} do"]
        for archive, path in archives:
            if archive.os != system:
                continue
            source = [
                f"url {ruby_string(config.download_url(homebrew.download_from, archive.artifact))}",
                f"sha256 {ruby_string(compute_hashes(path)[2])}",
            ]
            if archive.cpu is None:
                lines += [f"    {line}" for line in source]
            else:
                lines += [f"    on_{archive.cpu} do", *(f"      {line}" for line in source), "    end"]
        lines.append("  end")
    macos = [f"bin.install {ruby_string(homebrew.binary)}"]
    macos += [f"{asset.destination}.install {ruby_string(asset.source)}" for asset in homebrew.assets]
    # The Linux tar.<arch> holds usr/, which Homebrew enters, so its tree is the prefix.
    linux = ['prefix.install Dir["*"]']
    lines += ["", "  def install"]
    if systems == ["linux"]:
        lines += [f"    {line}" for line in linux]
    elif systems == ["macos"]:
        lines += [f"    {line}" for line in macos]
    else:
        lines += ["    if OS.linux?", *(f"      {line}" for line in linux), "    else"]
        lines += [*(f"      {line}" for line in macos), "    end"]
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
