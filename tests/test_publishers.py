import unittest

from support import MemoryBucket, Project

from yesb.publish.direct import find_artifacts, upload_artifacts
from yesb.publish.docker import docker_command
from yesb.publish.homebrew import find_archives, generate_formula
from yesb.publish.repository import reject_published_release, release_marker_key
from yesb.repo.apt import merge_packages


class DirectTests(unittest.TestCase):
    def test_uploads_artifacts_with_checksums_once(self):
        project = Project(
            self,
            '\n[[release.artifacts]]\nname = "example-{version}.zip"\n',
            files={"dist/example-1.2.3.zip": "archive"},
        )
        bucket = MemoryBucket()

        upload_artifacts(bucket, "releases", find_artifacts(project.config()))
        first = dict(bucket.objects)
        upload_artifacts(bucket, "releases", find_artifacts(project.config()))

        self.assertEqual(set(first), {"releases/example-1.2.3.zip", "releases/example-1.2.3.zip.sha256"})
        self.assertTrue(first["releases/example-1.2.3.zip.sha256"].decode().endswith("  example-1.2.3.zip\n"))
        self.assertEqual(bucket.objects, first)

    def test_missing_artifact_fails_before_upload(self):
        project = Project(self, '\n[[release.artifacts]]\nname = "example-{version}.zip"\n')
        with self.assertRaisesRegex(RuntimeError, "missing release artifact.*example-1.2.3.zip"):
            find_artifacts(project.config())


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

[[release.artifacts]]
name = "example-{version}-macos-x86_64.zip"

[[release.artifacts]]
name = "example-{version}-macos-arm64.zip"

[homebrew]
tap = "example/tap"
formula = "example"

[[homebrew.assets]]
source = "share/man/man1/example.1"
destination = "man1"

[[homebrew.archives]]
artifact = "example-{version}-macos-x86_64.zip"
architecture = "x86_64"
url = "https://downloads.example.com/example-{version}-macos-x86_64.zip"

[[homebrew.archives]]
artifact = "example-{version}-macos-arm64.zip"
architecture = "arm64"
url = "https://downloads.example.com/example-{version}-macos-arm64.zip"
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
        self.assertIn("https://downloads.example.com/example-1.2.3-macos-arm64.zip", formula)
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

    def test_published_versions_cannot_be_republished(self):
        with self.assertRaisesRegex(RuntimeError, "app 3.0.0 is already published"):
            reject_published_release({"rpm/app-3.0.0-1.x86_64.rpm"}, {"rpm/app-3.0.0-1.x86_64.rpm"}, "app", "3.0.0")
        reject_published_release({"rpm/app-2.9.0-1.x86_64.rpm"}, {"rpm/app-3.0.0-1.x86_64.rpm"}, "app", "3.0.0")
        self.assertEqual(release_marker_key("rpm", "app", "3.0.0"), "rpm/.published/app/3.0.0.published")


if __name__ == "__main__":
    unittest.main()
