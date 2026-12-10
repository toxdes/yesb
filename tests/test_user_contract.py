"""What existing apt and dnf users depend on.

A change that fails here makes users edit sources, re-import keys, or run
`apt update --allow-releaseinfo-change`. Update this test only with a
migration plan for those users.
"""

import tempfile
import unittest
from pathlib import Path

from support import Project

from yesb.publish import apt
from yesb.repo.apt import build_release

DEFAULTS = """
name = "Example Tool"
description = "An example"
maintainer = "Example <example@example.com>"
license = "MIT"

[build]
platforms = ["linux/amd64"]

[packages.example.deb]

[packages.example.rpm]

[bucket]
url = "https://packages.example.com"
origin = "example"

[repositories.apt]
from = "bucket"

[repositories.rpm]
from = "bucket"
"""


class UserContractTests(unittest.TestCase):
    def setUp(self):
        self.config = Project(self, DEFAULTS).config()

    def test_repository_locations(self):
        config = self.config
        self.assertEqual(
            (config.repositories["apt"].prefix, config.repositories["rpm"].prefix, config.bucket.prefix),
            ("apt", "rpm", "releases"),
        )
        self.assertEqual(apt.Layout(self.config).pool("example"), "apt/pool/main/e/example")

    def test_apt_release_identity(self):
        options = apt.repository_options(self.config, {})
        with tempfile.TemporaryDirectory() as directory:
            build_release(
                Path(directory),
                **{key: options[key] for key in ("suite", "component", "archs", "origin", "label")},
            )
            fields = dict(
                line.split(": ", 1) for line in (Path(directory) / "Release").read_text().splitlines() if ": " in line
            )

        self.assertEqual(
            {key: fields[key] for key in ("Origin", "Label", "Suite", "Codename", "Components")},
            {
                "Origin": "example",
                "Label": "Example Tool",
                "Suite": "stable",
                "Codename": "stable",
                "Components": "main",
            },
        )

    def test_package_names(self):
        self.assertEqual([package.name for package in self.config.having("deb")], ["example"])
        files = (self.config.artifacts["example.deb.amd64"].file, self.config.artifacts["example.rpm.amd64"].file)
        self.assertEqual(files, ("example_1.2.3_amd64.deb", "example-1.2.3-1.x86_64.rpm"))


if __name__ == "__main__":
    unittest.main()
