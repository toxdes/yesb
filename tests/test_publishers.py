import hashlib
import http.server
import re
import subprocess
import threading
import tempfile
import unittest
import zipfile
from unittest.mock import patch
from pathlib import Path

from support import MemoryBucket, MemoryReleases, Project

from yesb.config import ConfigError

from yesb.plan import Change, Command, Context, Delete, Plan, apply, render, tree_uploads
from yesb.publish import apt, github, homebrew, repository, rpm
from yesb.publish import bucket as bucket_target
from yesb.publish.docker import docker_command, published
from yesb.publish.homebrew import find_archives, generate_formula
from yesb.publish.repository import bind, release_markers, release_state
from yesb.repo.apt import merge_packages


def context(test, config, bucket):
    workdir = tempfile.TemporaryDirectory()
    test.addCleanup(workdir.cleanup)
    return Context(config, workdir.name, bucket=bucket)


ZIP = (
    '\n[artifacts.zip]\nfile = "example-{version}.zip"\n'
    '\n[bucket]\nurl = "https://downloads.example.com"\nartifacts = ["zip"]\n'
)


class BucketTests(unittest.TestCase):
    def plan(self, project, bucket):
        return bucket_target.plan(context(self, project.config(), bucket))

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
                (Change.ADD, "releases/example.latest"),
            ],
        )
        self.assertTrue(bucket.objects["releases/example-1.2.3.zip.sha256"].decode().endswith("  example-1.2.3.zip\n"))
        self.assertEqual(bucket.objects["releases/example.latest"], b"1.2.3\n")
        self.assertFalse(second.changed)
        self.assertEqual(second.blockers, [])

    def test_the_install_script_is_replaced_when_it_changes(self):
        toml = (
            '\n[build]\nplatforms = ["linux/amd64"]\n\n[packages.example.archive]\n\n[bucket]\nurl = "https://downloads.example.com"\nartifacts = ["archive", "install_script"]\n'
            '\n[packages.example.install_script]\nfrom = "bucket"\n'
        )
        files = {"dist/example_1.2.3_linux_amd64.tar.gz": "tar", "dist/example-install.sh": "#!/bin/sh\n"}
        project = Project(self, toml, files=files)
        for published, change in ((None, Change.ADD), (b"#!/bin/sh\n", Change.KEEP), (b"old", Change.CHANGE)):
            objects = {} if published is None else {"releases/example-install.sh": published}
            actions = self.plan(project, MemoryBucket(objects)).actions
            script = next(action for action in actions if action.key == "releases/example-install.sh")
            self.assertEqual((script.change, script.headers["CacheControl"]), (change, "no-cache"))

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

    def test_an_older_version_shows_the_pointer_moving_back(self):
        project = Project(self, ZIP, files={"dist/example-1.2.3.zip": "archive"})

        plan = self.plan(project, MemoryBucket({"releases/example.latest": b"1.2.4\n"}))

        self.assertEqual(plan.actions[-1].change, Change.CHANGE)
        self.assertEqual(plan.actions[-1].label, "releases/example.latest  1.2.4 -> 1.2.3")
        self.assertEqual(plan.actions[-1].headers["CacheControl"], "no-cache")

    def test_missing_artifact_fails_before_planning(self):
        project = Project(self, ZIP)
        with self.assertRaisesRegex(
            RuntimeError, "missing from .*dist: example-1.2.3.zip; yesb build does not make files without a source"
        ):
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
        packages, markers = {"apt/pool/a_1.deb"}, ["apt/.published/a/1.published"]
        self.assertEqual(release_state({"apt/pool/a_0.deb"}, packages, markers), "new")
        self.assertEqual(release_state({"apt/pool/a_1.deb", *markers}, packages, markers), "published")
        self.assertEqual(release_state({"apt/pool/a_1.deb"}, packages, markers), ["apt/pool/a_1.deb"])
        self.assertEqual(release_markers("rpm", ["app"], "3.0.0"), ["rpm/.published/app/3.0.0.published"])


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
    def test_inspect_requires_explicit_absence(self):
        tag = "docker.io/example/tool:1.2.3"
        with patch("yesb.publish.docker.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0)
            self.assertTrue(published(tag))
            run.return_value = subprocess.CompletedProcess([], 1, stderr=f"ERROR: {tag}: not found\n")
            self.assertFalse(published(tag))
            for error in ["unauthorized", "timeout", "other: not found", ""]:
                run.return_value = subprocess.CompletedProcess([], 1, stderr=error)
                with self.assertRaisesRegex(RuntimeError, "could not inspect"):
                    published(tag)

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

[bucket]
url = "https://downloads.example.com"
artifacts = ["macos.amd64", "macos.arm64"]

[packages.example.homebrew]
tap = "example/tap"
from = "bucket"
formula = "example"
archives = { macos_amd64 = "macos.amd64", macos_arm64 = "macos.arm64" }

[[packages.example.homebrew.assets]]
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

        package = config.packages["example"]
        formula = generate_formula(config, package, find_archives(config, package))

        self.assertIn("class Example < Formula", formula)
        self.assertIn("depends_on :macos", formula)
        self.assertIn("  on_macos do\n    on_intel do\n", formula)
        self.assertIn("    on_arm do\n", formula)
        self.assertNotIn("on_linux", formula)
        self.assertIn('bin.install "example"', formula)
        self.assertIn('man1.install "share/man/man1/example.1"', formula)
        self.assertIn('url "https://downloads.example.com/releases/example-1.2.3-macos-arm64.zip"', formula)
        self.assertEqual(config.packages["example"].homebrew.remote, "git@github.com:example/homebrew-tap.git")

    def test_linux_archives_install_their_tree_and_each_os_gets_its_own(self):
        toml = (
            HOMEBREW.replace(
                'archives = { macos_amd64 = "macos.amd64", macos_arm64 = "macos.arm64" }',
                'archives = { macos = "macos.amd64", linux = "archive" }',
            )
            .replace('artifacts = ["macos.amd64", "macos.arm64"]', 'artifacts = ["macos.amd64", "archive"]')
            .replace("[artifacts.", '[build]\nplatforms = ["linux/amd64", "linux/arm64"]\n\n[packages.example.archive]\n\n[artifacts.', 1)
        )
        files = {
            "dist/example-1.2.3-macos-x86_64.zip": "mac",
            "dist/example_1.2.3_linux_amd64.tar.gz": "linux intel",
            "dist/example_1.2.3_linux_arm64.tar.gz": "linux arm",
        }
        config = Project(self, toml, files=files).config()

        package = config.packages["example"]
        formula = generate_formula(config, package, find_archives(config, package))

        self.assertNotIn("depends_on", formula)
        self.assertIn('  on_macos do\n    url "https://downloads.example.com/releases/example-1.2.3-macos-x86_64.zip"', formula)
        self.assertIn('  on_linux do\n    on_intel do\n      url "https://downloads.example.com/releases/example_1.2.3_linux_amd64.tar.gz"', formula)
        self.assertIn('    if OS.linux?\n      prefix.install Dir["*"]\n    else\n      bin.install "example"', formula)

    def test_plan_blocks_when_an_archive_lacks_a_file_the_formula_installs(self):
        project = Project(self, HOMEBREW)
        (project.root / "dist").mkdir()
        for cpu in ("x86_64", "arm64"):
            with zipfile.ZipFile(project.root / f"dist/example-1.2.3-macos-{cpu}.zip", "w") as archive:
                archive.writestr("example-1.2.3/example", "binary")
                archive.writestr("example-1.2.3/share/man/man1/example.1.gz", "page")
        config = project.config()

        plan = homebrew.plan(Context(config, project.root))

        self.assertEqual(
            plan.blockers,
            [
                f"example-1.2.3-macos-{cpu}.zip: has no share/man/man1/example.1, which the formula installs"
                for cpu in ("x86_64", "arm64")
            ],
        )

    def test_archive_keys_name_an_os_and_cover_both_cpus(self):
        cases = [
            ('{ x86_64 = "macos.amd64", arm64 = "macos.arm64" }', "homebrew.archives.x86_64: renamed to macos_amd64"),
            ('{ macos_amd64 = "macos.amd64" }', "homebrew.archives: macOS needs macos_amd64 and macos_arm64"),
            ('{ macos = "macos.amd64", linux_amd64 = "macos.arm64" }', "homebrew.archives: Linux needs linux_amd64 and linux_arm64"),
        ]
        for archives, message in cases:
            toml = HOMEBREW.replace('{ macos_amd64 = "macos.amd64", macos_arm64 = "macos.arm64" }', archives)
            with self.subTest(archives), self.assertRaisesRegex(ConfigError, re.escape(message)):
                Project(self, toml).config()


class RepositoryTests(unittest.TestCase):
    def test_apt_merge_keeps_other_projects_and_only_the_current_version(self):
        existing = (
            "Package: example\nVersion: 2.9.0\nArchitecture: amd64\nFilename: pool/e/example_2.9.0_amd64.deb\n\n"
            "Package: example-hub\nVersion: 2.9.0\nArchitecture: amd64\nFilename: pool/e/example-hub_2.9.0_amd64.deb\n\n"
            "Package: exam\nVersion: 1.0.0\nArchitecture: amd64\nFilename: pool/e/exam_1.0.0_amd64.deb\n"
        )
        current = (
            "Package: example\nVersion: 3.0.0\nArchitecture: amd64\nFilename: pool/e/example_3.0.0_amd64.deb\n\n"
            "Package: example-hub\nVersion: 3.0.0\nArchitecture: amd64\nFilename: pool/e/example-hub_3.0.0_amd64.deb\n"
        )

        merged = merge_packages(existing, current, ["example", "example-hub"])

        self.assertEqual(merged.count("Version: 3.0.0"), 2)
        self.assertNotIn("Version: 2.9.0", merged)
        self.assertIn("Package: exam\n", merged)


    def test_apt_merge_adds_history_entries_of_the_project(self):
        current = "Package: example\nVersion: 3.0.0\nArchitecture: amd64\nFilename: pool/e/example_3.0.0_amd64.deb\n"
        history = "Package: example\nVersion: 2.9.0\nArchitecture: amd64\nFilename: pool/gh/v2.9.0/example_2.9.0_amd64.deb\n"

        merged = merge_packages("", current, ["example"], history)

        self.assertIn("Version: 3.0.0", merged)
        self.assertIn("Filename: pool/gh/v2.9.0/example_2.9.0_amd64.deb", merged)


HISTORY = f"""description = "An example"
maintainer = "Example <example@example.com>"
license = "MIT"

[build]
platforms = ["linux/amd64"]

[packages.example.deb]

[github]
repository = "o/example"
tag = "v{{version}}"
artifacts = ["deb"]

[bucket]
url = "https://packages.example.com"
origin = "repo_origin"

[repositories.apt]
from = "bucket"
history = "MODE"
"""


def stanza(version, filename, content=b""):
    return (
        f"Package: example\nVersion: {version}\nArchitecture: amd64\nFilename: {filename}\n"
        f"SHA256: {hashlib.sha256(content).hexdigest()}"
    )


class HistoryTests(unittest.TestCase):
    def history(self, mode, releases, existing):
        project = Project(self, HISTORY.replace("MODE", mode), version="1.3.0")
        config = project.config()
        context = Context(config, project.root, releases=releases)
        index = "\n\n".join(
            [
                stanza("1.0.0", "pool/gh/v1.0.0/example_1.0.0_amd64.deb"),
                stanza("1.1.0", "pool/main/e/example/example_1.1.0_amd64.deb", b"1.1"),
                stanza("1.2.0", "pool/main/e/example/example_1.2.0_amd64.deb", b"1.2"),
                stanza("1.3.0", "pool/main/e/example/example_1.3.0_amd64.deb", b"1.3"),
            ]
        )
        return apt.history_stanzas(context, apt.Layout(config), index, existing)

    def test_github_keeps_archived_versions_and_archives_those_github_holds(self):
        releases = MemoryReleases(
            {
                "v1.1.0": {"example_1.1.0_amd64.deb": b"1.1"},
                "v1.2.0": {"example_1.2.0_amd64.deb": b"rebuilt"},
            }
        )

        history = self.history("github", releases, set())

        self.assertEqual(
            history,
            "\n\n".join(
                [
                    stanza("1.0.0", "pool/gh/v1.0.0/example_1.0.0_amd64.deb"),
                    stanza("1.1.0", "pool/gh/example/v1.1.0/example_1.1.0_amd64.deb", b"1.1"),
                ]
            ),
        )

    def test_rpm_keeps_legacy_paths_and_qualifies_new_entries(self):
        config = Project(self, HISTORY.replace("MODE", "github").replace("deb", "rpm").replace(
            "repositories.apt", "repositories.rpm").replace("o/example", "o/project")).config()
        old = "gh/v1.0.0/example-1.0.0-1.x86_64.rpm"
        new = "example-1.1.0-1.x86_64.rpm"
        records = [dict(name="example", version=v, href=f, sha256=hashlib.sha256(b"rpm").hexdigest())
                   for v, f in [("1.0.0", old), ("1.1.0", new)]]
        context = Context(config, config.root, releases=MemoryReleases({"v1.1.0": {new: b"rpm"}}))
        with patch.object(rpm, "primary_packages", return_value=records), patch.object(rpm, "relocate") as move:
            locations = rpm.history_locations(context, "metadata", set())
        qualified = "gh/project/v1.1.0/" + new
        move.assert_called_once_with("metadata", new, qualified)
        self.assertCountEqual(locations, [old, qualified])

    def test_bucket_keeps_versions_still_in_storage(self):
        existing = {"apt/pool/main/e/example/example_1.2.0_amd64.deb"}

        history = self.history("bucket", MemoryReleases(), existing)

        self.assertEqual(history, stanza("1.2.0", "pool/main/e/example/example_1.2.0_amd64.deb", b"1.2"))

    def test_github_history_needs_a_redirect_to_the_release(self):
        project = Project(self, HISTORY.replace("MODE", "github"))
        context = Context(project.config(), project.root)
        plan = Plan("apt")
        expected = "https://github.com/o/example/releases/download/v1.2.3/example_1.2.3_amd64.deb"
        with patch.object(repository, "location", return_value=expected):
            repository.check_redirect(context, plan, "apt/pool/gh", "example_1.2.3_amd64.deb")
        self.assertEqual(plan.blockers, [])

        with patch.object(repository, "location", return_value=None):
            repository.check_redirect(context, plan, "apt/pool/gh", "example_1.2.3_amd64.deb")
        self.assertEqual(
            plan.blockers,
            [
                "history = github needs a redirect from https://packages.example.com/apt/pool/gh/example/* to "
                "https://github.com/o/example/releases/download/* "
                "(checked https://packages.example.com/apt/pool/gh/example/v1.2.3/example_1.2.3_amd64.deb)"
            ],
        )

    def test_location_reports_a_redirect_without_following_it(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_HEAD(self):
                self.send_response(302 if self.path == "/moved" else 404)
                self.send_header("Location", "https://example.com/target")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"

        self.assertEqual(repository.location(f"{base}/moved"), "https://example.com/target")
        self.assertIsNone(repository.location(f"{base}/missing"))



SHARED = f"""description = "An example"
maintainer = "Example <example@example.com>"
license = "MIT"

[build]
platforms = ["linux/amd64"]

[packages.example.deb]

[packages.example.rpm]

[bucket]
url = "https://packages.example.com"
origin = "repo_origin"
label = "repo_label"

[repositories.apt]
from = "bucket"

[repositories.rpm]
from = "bucket"
"""
SHARED_FILES = {"dist/example_1.2.3_amd64.deb": "deb", "dist/example-1.2.3-1.x86_64.rpm": "rpm"}


class SharedRepositoryTests(unittest.TestCase):
    """Projects publishing into one repository must agree on its identity."""

    def plan(self, target, objects):
        config = Project(self, SHARED, files=SHARED_FILES).config()
        workdir = tempfile.TemporaryDirectory()
        self.addCleanup(workdir.cleanup)
        context = Context(config, workdir.name, allow_unsigned=True, bucket=MemoryBucket(objects))
        return target.plan(context)

    def test_apt_blocks_a_different_origin_or_label(self):
        release = b"Origin: repo_origin\nLabel: Other\nSuite: stable\n"

        plan = self.plan(apt, {"apt/dists/stable/Release": release})

        self.assertEqual(len(plan.blockers), 1)
        self.assertIn("published Label is 'Other', not 'repo_label'", plan.blockers[0])

    def test_rpm_blocks_a_repo_file_of_another_origin(self):
        plan = self.plan(rpm, {"rpm/other_origin.repo": b"[other_origin]\n"})

        self.assertEqual(
            plan.blockers,
            [
                "rpm/other_origin.repo exists, so this repository's [bucket] origin is 'other_origin', not 'repo_origin'; "
                "projects sharing a repository must use the same origin"
            ],
        )

    def test_repo_file_names_the_shared_repository(self):
        config = Project(self, SHARED).config()

        self.assertEqual(
            rpm.repo_file(config, signed=True),
            "[repo_origin]\nname=repo_label\nbaseurl=https://packages.example.com/rpm\nenabled=1\n"
            "gpgcheck=1\nrepo_gpgcheck=1\ngpgkey=https://packages.example.com/rpm/pubkey.asc\n",
        )
        self.assertIn("gpgcheck=0\n", rpm.repo_file(config, signed=False))


class ServeTests(unittest.TestCase):
    def test_takes_the_next_free_port_unless_one_is_named(self):
        handler = http.server.SimpleHTTPRequestHandler
        taken = [bind(None, handler)]
        self.addCleanup(lambda: [server.server_close() for server in taken])
        taken.append(bind(None, handler))

        self.assertGreater(taken[1].server_port, taken[0].server_port)
        self.assertEqual(taken[0].server_address[0], "127.0.0.1")
        with self.assertRaisesRegex(RuntimeError, f"port {taken[0].server_port} is in use; pass another --port"):
            bind(taken[0].server_port, handler)


if __name__ == "__main__":
    unittest.main()
