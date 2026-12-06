import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path

from support import MemoryBucket, MemoryReleases, Project

from yesb.plan import Change, Command, Context, Delete, Plan, apply, render, tree_uploads
from yesb.publish import direct, github
from yesb.publish.docker import docker_command
from yesb.publish.homebrew import find_archives, generate_formula
from yesb.publish.repository import release_marker_key, release_state
from yesb.repo.apt import merge_packages


def context(test, config, bucket):
    workdir = tempfile.TemporaryDirectory()
    test.addCleanup(workdir.cleanup)
    return Context(config, workdir.name, bucket=bucket)


ZIP = '\n[artifacts.zip]\nfile = "example-{version}.zip"\n\n[direct]\nartifacts = ["zip"]\n'


class DirectTests(unittest.TestCase):
    def plan(self, project, bucket):
        return direct.plan(context(self, project.config(), bucket))

    def test_publishing_twice_converges_to_no_changes(self):
        project = Project(self, ZIP, files={"dist/example-1.2.3.zip": "archive"})
        bucket = MemoryBucket()

        first = self.plan(project, bucket)
        apply(first, context(self, project.config(), bucket))
        second = self.plan(project, bucket)

        self.assertEqual(
            [(a.change, a.key) for a in first.actions],
            [
                (Change.ADD, "releases/example-1.2.3.zip"),
                (Change.ADD, "releases/example-1.2.3.zip.sha256"),
            ],
        )
        self.assertTrue(bucket.objects["releases/example-1.2.3.zip.sha256"].decode().endswith("  example-1.2.3.zip\n"))
        self.assertFalse(second.changed)
        self.assertEqual(second.blockers, [])

    def test_a_different_file_under_a_published_name_blocks(self):
        project = Project(self, ZIP, files={"dist/example-1.2.3.zip": "rebuilt"})
        bucket = MemoryBucket(
            {
                "releases/example-1.2.3.zip": b"original",
                "releases/example-1.2.3.zip.sha256": b"0" * 64 + b"  example-1.2.3.zip\n",
            }
        )

        plan = self.plan(project, bucket)

        self.assertEqual(
            plan.blockers,
            [f"releases/example-1.2.3.zip: published checksum differs from {project.root / 'dist/example-1.2.3.zip'}"],
        )
        with self.assertRaisesRegex(RuntimeError, "plan is blocked"):
            apply(plan, context(self, project.config(), bucket))
        self.assertEqual(bucket.objects["releases/example-1.2.3.zip"], b"original")

    def test_missing_artifact_fails_before_planning(self):
        project = Project(self, ZIP)
        with self.assertRaisesRegex(RuntimeError, "missing from .*dist: example-1.2.3.zip; run yesb build"):
            self.plan(project, MemoryBucket())


GITHUB = (
    '\n[artifacts.zip]\nfile = "example-{version}.zip"\n'
    '\n[github]\nrepository = "owner/example"\ntag = "v{version}"\nartifacts = ["zip"]\n'
)
ZIP_SUM = hashlib.sha256(b"archive").hexdigest()


def commit_all(root):
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "init", "--quiet"], check=True)
    subprocess.run([*git, "add", "--all"], check=True)
    subprocess.run([*git, "commit", "--quiet", "-m", "release"], check=True)
    return subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


class GitHubTests(unittest.TestCase):
    def context(self, project, releases):
        workdir = tempfile.TemporaryDirectory()
        self.addCleanup(workdir.cleanup)
        return Context(project.config(), workdir.name, releases=releases)

    def test_creates_the_tag_at_head_and_converges(self):
        project = Project(self, GITHUB, files={"dist/example-1.2.3.zip": "archive"})
        head = commit_all(project.root)
        releases = MemoryReleases(commits={head})

        first = github.plan(self.context(project, releases))
        self.assertEqual(
            render(first),
            f"github\n  + release v1.2.3 (new tag at {head[:12]})\n  + v1.2.3/example-1.2.3.zip\n  + v1.2.3/SHA256SUMS",
        )
        apply(first, self.context(project, releases))

        self.assertEqual(releases.tags["v1.2.3"], head)
        self.assertEqual(
            releases.releases["v1.2.3"],
            {"example-1.2.3.zip": b"archive", "SHA256SUMS": f"{ZIP_SUM}  example-1.2.3.zip\n".encode()},
        )
        second = github.plan(self.context(project, releases))
        self.assertFalse(second.changed)
        self.assertEqual(second.blockers, [])

    def test_unpushed_head_blocks_a_new_tag(self):
        project = Project(self, GITHUB, files={"dist/example-1.2.3.zip": "archive"})
        head = commit_all(project.root)

        plan = github.plan(self.context(project, MemoryReleases()))

        self.assertEqual(plan.blockers, [f"v1.2.3: HEAD {head[:12]} is not pushed to owner/example"])

    def test_an_existing_tag_gets_a_release_without_checking_head(self):
        project = Project(self, GITHUB, files={"dist/example-1.2.3.zip": "archive"})
        releases = MemoryReleases(tags={"v1.2.3": "abc"})

        plan = github.plan(self.context(project, releases))
        apply(plan, self.context(project, releases))

        self.assertEqual(plan.actions[0].label, "release v1.2.3")
        self.assertEqual(releases.tags["v1.2.3"], "abc")
        self.assertEqual(sorted(releases.releases["v1.2.3"]), ["SHA256SUMS", "example-1.2.3.zip"])

    def test_completes_a_partial_release(self):
        project = Project(self, GITHUB, files={"dist/example-1.2.3.zip": "archive"})
        releases = MemoryReleases({"v1.2.3": {"example-1.2.3.zip": b"archive"}})

        plan = github.plan(self.context(project, releases))

        self.assertEqual(
            [(action.change, action.label) for action in plan.actions],
            [(Change.KEEP, "v1.2.3/example-1.2.3.zip"), (Change.ADD, "v1.2.3/SHA256SUMS")],
        )

    def test_a_different_published_file_blocks(self):
        project = Project(self, GITHUB, files={"dist/example-1.2.3.zip": "rebuilt"})
        releases = MemoryReleases({"v1.2.3": {"example-1.2.3.zip": b"archive"}})

        plan = github.plan(self.context(project, releases))

        self.assertEqual(
            plan.blockers,
            [f"v1.2.3/example-1.2.3.zip: published file differs from {project.root / 'dist/example-1.2.3.zip'}"],
        )
        with self.assertRaisesRegex(RuntimeError, "plan is blocked"):
            apply(plan, self.context(project, releases))
        self.assertEqual(releases.releases["v1.2.3"], {"example-1.2.3.zip": b"archive"})


class PlanTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for key in ("repo/pool/a.deb", "repo/pool/b.deb", "repo/Release"):
            (self.root / key).parent.mkdir(parents=True, exist_ok=True)
            (self.root / key).write_text(key)

    def uploads(self, existing, manifest=None):
        manifest = manifest or {"repo/pool/a.deb", "repo/pool/b.deb", "repo/Release"}
        return tree_uploads(
            self.root,
            manifest,
            existing,
            order=lambda key: 0 if "pool" in key.parts else 1,
            headers=lambda key: {},
            immutable=lambda key: "pool" in key.parts,
        )

    def test_existing_payloads_are_kept_and_existing_metadata_replaced(self):
        uploads = self.uploads({"repo/pool/a.deb", "repo/Release"})
        self.assertEqual(
            [(u.change, u.key) for u in uploads],
            [
                (Change.KEEP, "repo/pool/a.deb"),
                (Change.ADD, "repo/pool/b.deb"),
                (Change.CHANGE, "repo/Release"),
            ],
        )

    def test_staged_files_must_match_the_manifest(self):
        with self.assertRaisesRegex(RuntimeError, "differs from the approved publication manifest"):
            self.uploads(set(), manifest={"repo/Release"})

    def test_apply_skips_kept_objects_and_deletes_after_uploads(self):
        bucket = MemoryBucket({"repo/pool/a.deb": b"published", "repo/pool/old.deb": b"old"})
        plan = Plan("apt", [*self.uploads({"repo/pool/a.deb"}), Delete("repo/pool/old.deb")])

        apply(plan, Context(None, self.root, bucket=bucket))

        self.assertEqual(bucket.objects["repo/pool/a.deb"], b"published")
        self.assertEqual(bucket.objects["repo/pool/b.deb"], b"repo/pool/b.deb")
        self.assertNotIn("repo/pool/old.deb", bucket.objects)

    def test_render_hides_unchanged_unless_verbose(self):
        plan = Plan("docker", [Command("image:1.2.3", ("true",), Change.KEEP)])
        self.assertEqual(render(plan), "docker\n  (no changes)")
        self.assertEqual(render(plan, verbose=True), "docker\n  = image:1.2.3")
        plan.blockers.append("example 1.2.3 is partially published")
        self.assertEqual(render(plan), "docker\n  ! example 1.2.3 is partially published")

    def test_release_state(self):
        packages, marker = {"apt/pool/a_1.deb"}, "apt/.published/a/1.published"
        self.assertEqual(release_state({"apt/pool/a_0.deb"}, packages, marker), "new")
        self.assertEqual(release_state({"apt/pool/a_1.deb", marker}, packages, marker), "published")
        self.assertEqual(release_state({"apt/pool/a_1.deb"}, packages, marker), ["apt/pool/a_1.deb"])
        self.assertEqual(release_marker_key("rpm", "app", "3.0.0"), "rpm/.published/app/3.0.0.published")


DOCKER = """
[docker]
image = "docker.io/example/example"
platforms = ["linux/amd64", "linux/arm64"]
publish_latest = {latest}
target = "runtime"

[docker.args]
EXAMPLE = "value"
"""


class DockerTests(unittest.TestCase):
    def command(self, latest):
        project = Project(self, DOCKER.format(latest=latest), files={"Dockerfile.runtime": "FROM scratch\n"})
        return docker_command(project.config(), "deadbeef")

    def test_builds_versioned_and_latest_tags(self):
        command = self.command("true")

        self.assertEqual(command[:5], ["docker", "buildx", "build", "--platform", "linux/amd64,linux/arm64"])
        for value in ("EXAMPLE=value", "VERSION=1.2.3", "GIT_SHA=deadbeef", "runtime", "--push"):
            self.assertIn(value, command)
        self.assertIn("docker.io/example/example:1.2.3", command)
        self.assertIn("docker.io/example/example:latest", command)

    def test_latest_tag_is_opt_in(self):
        self.assertNotIn("docker.io/example/example:latest", self.command("false"))


HOMEBREW = """
name = "Example"
description = "An example command"
homepage = "https://example.com"

[artifacts."macos.amd64"]
file = "example-{version}-macos-x86_64.zip"

[artifacts."macos.arm64"]
file = "example-{version}-macos-arm64.zip"

[direct]
artifacts = ["macos.amd64", "macos.arm64"]

[downloads]
from = "direct"

[hosting]
public_base_url = "https://downloads.example.com"

[homebrew]
tap = "example/tap"
formula = "example"
archives = { x86_64 = "macos.amd64", arm64 = "macos.arm64" }

[[homebrew.assets]]
source = "share/man/man1/example.1"
destination = "man1"
"""


class HomebrewTests(unittest.TestCase):
    def test_formula_selects_archive_per_architecture(self):
        project = Project(
            self,
            HOMEBREW,
            files={"dist/example-1.2.3-macos-x86_64.zip": "intel", "dist/example-1.2.3-macos-arm64.zip": "arm"},
        )
        config = project.config()

        formula = generate_formula(config, find_archives(config))

        self.assertIn("class Example < Formula", formula)
        self.assertIn("on_intel do", formula)
        self.assertIn("on_arm do", formula)
        self.assertIn('bin.install "example"', formula)
        self.assertIn('man1.install "share/man/man1/example.1"', formula)
        self.assertIn('url "https://downloads.example.com/releases/example-1.2.3-macos-arm64.zip"', formula)
        self.assertEqual(config.homebrew.remote, "git@github.com:example/homebrew-tap.git")


class RepositoryTests(unittest.TestCase):
    def test_apt_merge_keeps_other_projects_and_only_the_current_version(self):
        existing = (
            "Package: vylk\nVersion: 2.9.0\nArchitecture: amd64\nFilename: pool/v/vylk_2.9.0_amd64.deb\n\n"
            "Package: other\nVersion: 2.0.0\nArchitecture: amd64\nFilename: pool/o/other_2.0.0_amd64.deb\n"
        )
        current = "Package: vylk\nVersion: 3.0.0\nArchitecture: amd64\nFilename: pool/v/vylk_3.0.0_amd64.deb\n"

        merged = merge_packages(existing, current, "vylk")

        self.assertIn("Version: 3.0.0", merged)
        self.assertNotIn("Version: 2.9.0", merged)
        self.assertIn("Package: other", merged)


if __name__ == "__main__":
    unittest.main()
