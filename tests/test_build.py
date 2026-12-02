import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from support import Project

from yesb.build import PACKAGER, package_spec

PACKAGES = """
description = "An example"
maintainer = "Example <example@example.com>"
license = "MIT"

[build]
platforms = ["linux/arm64"]

[package]
binary = "example"

[[package.archive.assets]]
source = "docs/example.1"
dest = "/usr/share/man/man1/example.1"

[deb]
[rpm]

[direct]
artifacts = ["tar.arm64"]
"""


class PackageSpecTests(unittest.TestCase):
    def test_spec_carries_resolved_names_and_assets(self):
        spec = package_spec(Project(self, PACKAGES).config())

        self.assertEqual(spec["version"], "1.2.3")
        self.assertEqual(
            spec["archs"]["arm64"]["files"],
            {
                "deb": "example_1.2.3_arm64.deb",
                "rpm": "example-1.2.3-1.aarch64.rpm",
                "tar": "example_1.2.3_arm64.tar.gz",
            },
        )
        self.assertEqual(
            spec["archive"]["assets"],
            [{"source": "docs/example.1", "dest": "/usr/share/man/man1/example.1", "mode": 0o644}],
        )
        json.dumps(spec)

    def test_packager_writes_the_archive_named_by_the_spec(self):
        project = Project(self, PACKAGES, files={"example": "#!/bin/sh\n", "docs/example.1": ".TH EXAMPLE 1\n"})
        spec = package_spec(project.config())
        with tempfile.TemporaryDirectory() as directory:
            packager = Path(directory) / "packager"
            output = Path(directory) / "output"
            packager.mkdir()
            (packager / "package.py").write_bytes(PACKAGER.read_bytes())
            (packager / "package-spec.json").write_text(json.dumps(spec))
            script = (
                "import runpy, sys; module = runpy.run_path(sys.argv[1]);"
                "spec = __import__('json').loads(module['SPEC'].read_text());"
                "module['build_tar'](spec, spec['archs']['arm64'], __import__('pathlib').Path(sys.argv[2]))"
            )
            environment = {
                **os.environ,
                "PACKAGE_ROOT": str(project.root),
                "OUTPUT_DIR": str(output),
                "TARGETARCH": "arm64",
            }
            output.mkdir()
            (Path(directory) / "staging").mkdir()
            subprocess.run(
                [sys.executable, "-c", script, str(packager / "package.py"), str(Path(directory) / "staging")],
                env=environment,
                check=True,
                capture_output=True,
            )

            listing = subprocess.run(
                ["tar", "-tzf", str(output / "example_1.2.3_arm64.tar.gz")], capture_output=True, text=True, check=True
            ).stdout

        self.assertIn("./usr/bin/example", listing.splitlines())
        self.assertIn("./usr/share/man/man1/example.1", listing.splitlines())


if __name__ == "__main__":
    unittest.main()
