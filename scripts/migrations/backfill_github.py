#!/usr/bin/env python3
"""Backfill verified legacy assets and optional Markdown on existing GitHub releases."""

import argparse
import difflib
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError)


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def repository(value):
    value = re.sub(r"^(https://github.com/|git@github.com:|ssh://git@github.com/)", "", value)
    value = value.rstrip("/").removesuffix(".git")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", value) or ".." in value:
        raise ValueError("expected a github.com owner/repository")
    return value.lower()


def discover():
    tags = output("git", "tag", "--list", "v*", "--sort=version:refname")
    return [tag for tag in tags.splitlines() if TAG.fullmatch(tag)]


def manifest(repo, tag, commit):
    def read(path):
        return output("git", "show", f"{commit}:{path}")

    config = tomllib.loads(read("release.toml"))
    project = config["project"]
    if repository(project["repository"]) != repo:
        raise ValueError("historical repository differs from target")
    version = read(project["version_file"])
    if tag != "v" + version:
        raise ValueError("tag and version file disagree")
    host = config["hosting"]
    prefix = host.get("release_prefix", "releases").strip("/")
    base = host["public_base_url"].rstrip("/") + "/" + (prefix + "/" if prefix else "")
    if not re.fullmatch(r"https://[a-zA-Z0-9.-]+/[a-zA-Z0-9_./-]*", base) or ".." in base:
        raise ValueError("invalid HTTPS download URL")
    names = []
    for entry in config["release"]["artifacts"]:
        template = entry["name"]
        name = template.replace("{version}", version)
        if "{version}" not in template or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]*", name):
            raise ValueError(f"invalid versioned artifact: {name!r}")
        if name in names:
            raise ValueError(f"duplicate artifact: {name}")
        names.append(name)
    return base, names


def verify(path, base):
    curl = ["curl", "-q", "-fsSL", "--proto", "=https", "--max-time", "300"]
    url = base + path.name
    checksum = output(*curl, url + ".sha256").split()
    if len(checksum) != 2 or checksum[1] != path.name or not re.fullmatch("[a-f0-9]{64}", checksum[0]):
        raise ValueError("invalid checksum file")
    subprocess.run([*curl, "-o", path, url], check=True)
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    if digest != checksum[0]:
        raise ValueError("checksum mismatch")
    return "sha256:" + digest


def snapshot(repo, tag, commit):
    def api(endpoint):
        return json.loads(output("gh", "api", "--hostname", "github.com", f"repos/{repo}/{endpoint}"))

    release = api(f"releases/tags/{tag}")
    if release["tag_name"] != tag or release["draft"] or release["immutable"] or release["prerelease"]:
        raise ValueError("requires an editable, published stable release")
    if api(f"commits/{tag}")["sha"] != commit:
        raise ValueError("local and remote commits differ")
    metadata = {key: release[key] for key in ("id", "name", "body", "published_at")}
    return metadata, {asset["name"]: asset.get("digest") for asset in release["assets"]}


def notes_diff(tag, old, new):
    lines = difflib.unified_diff(
        old.splitlines(True), new.splitlines(True), f"github/{tag}", f"local/{tag}"
    )
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                   for line in lines)


def backfill(repo, tag, exclusions, apply, root, report, notes_dir=None):
    commit = output("git", "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
    base, names = manifest(repo, tag, commit)
    report.update(commit=commit, source=base, excluded=sorted(exclusions))
    if exclusions.difference(names) or not set(names).difference(exclusions):
        raise ValueError("unknown exclusion or empty selection")
    metadata, existing = snapshot(repo, tag, commit)
    change = False
    if notes_dir is not None:
        body = (notes_dir / f"{tag}.md").read_text(encoding="utf-8")
        if not body.strip():
            raise ValueError("empty release notes")
        old = metadata["body"] or ""
        change = old != body
        report["notes"] = {
            "status": "update" if change else "keep",
            "diff": notes_diff(tag, old, body),
        }
    assets = report["assets"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = {n: pool.submit(verify, root / n, base) for n in names if n not in exclusions}
        for name, task in tasks.items():
            try:
                digest = task.result()
                if name in existing and existing[name] != digest:
                    raise ValueError("GitHub digest differs or is unavailable")
                assets[name] = {"digest": digest, "status": "keep" if name in existing else "missing"}
            except ERRORS as error:
                assets[name] = {"status": "blocked", "error": str(error)}
    if any(item["status"] == "blocked" for item in assets.values()):
        raise ValueError("asset verification failed")
    missing = [name for name in assets if name not in existing]
    if not apply or not (missing or change):
        return
    if snapshot(repo, tag, commit) != (metadata, existing):
        raise ValueError("release changed during verification")
    uploaded = existing
    if missing:
        # Reconcile even after a partial upload. Never overwrite existing assets.
        result = subprocess.run(["gh", "release", "upload", tag, "--repo", f"github.com/{repo}",
                                 *(root / name for name in missing)], stdout=sys.stderr)
        after, uploaded = snapshot(repo, tag, commit)
        if after != metadata:
            raise ValueError("release metadata changed")
        for name, item in assets.items():
            if uploaded.get(name) != item["digest"]:
                item.update(status="blocked", error="missing or incorrect digest after upload")
            elif name in missing:
                item["status"] = "uploaded"
        if result.returncode or any(item["status"] == "blocked" for item in assets.values()):
            raise ValueError("incomplete upload, inspect assets and rerun the dry run")
    if change:
        subprocess.run(
            ["gh", "api", "--hostname", "github.com", "--method", "PATCH",
             f"repos/{repo}/releases/{metadata['id']}", "--input", "-", "--silent"],
            input=json.dumps({"body": body}), text=True, check=True,
        )
        if snapshot(repo, tag, commit) != ({**metadata, "body": body}, uploaded):
            raise ValueError("release verification failed after notes update")
        report["notes"]["status"] = "updated"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", help="owner/repo (default: origin)")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--tag", action="append", help="vX.Y.Z, repeat for multiple releases")
    selection.add_argument("--all-tags", action="store_true", help="all local vX.Y.Z tags")
    parser.add_argument("--exclude", action="append", default=[], metavar="TAG:FILENAME")
    parser.add_argument("--notes-dir", type=Path, help="replace bodies from TAG.md after verification")
    parser.add_argument("--apply", action="store_true", help="apply verified asset and optional notes changes")
    parser.add_argument("--json", action="store_true", help="write a JSON report to stdout")
    args = parser.parse_args(argv)
    try:
        repo = repository(args.repo or output("git", "remote", "get-url", "origin"))
        tags = list(dict.fromkeys(args.tag or discover()))
    except ERRORS as error:
        parser.error(str(error))
    if not tags or not all(TAG.fullmatch(tag) for tag in tags):
        parser.error("select at least one stable vX.Y.Z tag")
    exclusions = {tag: set() for tag in tags}
    for spec in args.exclude:
        tag, _, name = spec.partition(":")
        if tag not in exclusions or not name:
            parser.error("expected --exclude TAG:FILENAME for a selected tag")
        exclusions[tag].add(name)
    reports = []
    for tag in tags:
        report = {"tag": tag, "assets": {}}
        reports.append(report)
        try:
            with tempfile.TemporaryDirectory() as directory:
                backfill(repo, tag, exclusions[tag], args.apply, Path(directory), report, args.notes_dir)
        except ERRORS as error:
            report["error"] = str(error)
        if not args.json:
            print(repo, tag, "apply" if args.apply else "dry run", report.get("source", ""))
            for name in sorted(exclusions[tag]):
                print("  excluded", name)
            for name, item in report["assets"].items():
                print(" ", item["status"], name, item.get("error", ""))
            if "notes" in report:
                print("  notes", report["notes"]["status"])
                print(report["notes"]["diff"])
            if "error" in report:
                print("  BLOCKED", report["error"])
    if args.json:
        print(json.dumps({"repository": repo, "apply": args.apply, "releases": reports}, indent=2))
    return int(any("error" in report for report in reports))


if __name__ == "__main__":
    sys.exit(main())
