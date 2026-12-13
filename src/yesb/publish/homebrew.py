"""Update the project formula in a Homebrew tap. Uploads no artifacts."""

import json
import re
import tarfile
import zipfile
from pathlib import PurePosixPath

from yesb.checksum import compute_hashes
from yesb.plan import Change, GitPush, Plan
from yesb.process import check_tools, run


def ruby_string(value):
    return json.dumps(value)


def formula_class_name(formula):
    return "".join(word[:1].upper() + word[1:] for word in re.findall(r"[a-z0-9]+", formula))


def find_archives(config, package):
    """Return (archive, path) pairs, failing when any archive is missing."""
    archives = package.homebrew.archives
    return list(zip(archives, config.output_paths(archive.artifact.id for archive in archives), strict=True))


def archive_paths(path):
    """The files and directories of a zip or tar archive as Homebrew installs from it, or None if it is neither.

    Homebrew enters an archive's only top-level directory, so paths start inside it.
    """
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
    elif tarfile.is_tarfile(path):
        with tarfile.open(path) as archive:
            names = archive.getnames()
    else:
        return None
    entries = {PurePosixPath(name).parts for name in names} - {()}
    entries |= {parts[:end] for parts in entries for end in range(1, len(parts))}
    if len({parts[0] for parts in entries}) == 1 and any(len(parts) > 1 for parts in entries):
        entries = {parts[1:] for parts in entries} - {()}
    return {"/".join(parts) for parts in entries}


def missing_from_archives(package, archives):
    """Blockers for each file the macOS install takes that its archive lacks."""
    homebrew = package.homebrew
    wanted = [homebrew.binary, *(asset.source for asset in homebrew.assets)]
    blockers = []
    for archive, path in archives:
        if archive.os != "macos":
            continue
        paths = archive_paths(path)
        if paths is None:
            blockers.append(f"{path.name}: not a zip or tar archive")
            continue
        blockers += [
            f"{path.name}: has no {source}, which the formula installs" for source in wanted if source not in paths
        ]
    return blockers


def generate_formula(config, package, archives):
    homebrew, project = package.homebrew, config.project
    lines = [
        f"class {formula_class_name(homebrew.formula)} < Formula",
        f"  desc {ruby_string(package.description or project.name)}",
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
    """One push per tap with the formula of every package it serves."""
    config = context.config
    check_tools("git")
    taps, blockers = {}, []
    for package in config.having("homebrew"):
        homebrew = package.homebrew
        archives = find_archives(config, package)
        blockers += missing_from_archives(package, archives)
        formula = generate_formula(config, package, archives)
        taps.setdefault((homebrew.tap, homebrew.remote, homebrew.branch), {})[f"Formula/{homebrew.formula}.rb"] = formula
    if blockers:
        return Plan("homebrew", blockers=blockers)
    pushes = []
    for index, ((name, remote, branch), formulas) in enumerate(taps.items()):
        tap = context.workdir / f"tap-{index}"
        run(["git", "clone", "--quiet", "--branch", branch, "--", remote, str(tap)])
        current = {path: (tap / path).read_text() if (tap / path).exists() else None for path in formulas}
        if all(text is None for text in current.values()):
            change = Change.ADD
        else:
            change = Change.KEEP if current == formulas else Change.CHANGE
        label = f"{name}: {', '.join(formulas)}"
        pushes.append(GitPush(label, tap, branch, formulas, f"Release {config.project.version}", change))
    return Plan("homebrew", pushes)
