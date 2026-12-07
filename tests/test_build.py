import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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

[[package.assets]]
source = "docs/example.1"
dest = "/usr/share/man/man1/example.1"
formats = ["tar"]

[[package.assets]]
source = "share"
dest = "/usr/share/example"
formats = ["tar"]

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
                "tar": "example_1.2.3_linux_arm64.tar.gz",
            },
        )
        self.assertEqual(
            spec["tar"]["assets"],
            [
                {"source": "docs/example.1", "dest": "/usr/share/man/man1/example.1", "mode": 0o644},
                {"source": "share", "dest": "/usr/share/example", "mode": 0o644},
            ],
        )
        self.assertEqual(spec["deb"]["assets"], [])
        self.assertEqual(spec["deb"]["scripts"], {})
        json.dumps(spec)

    def systemd_config(self):
        return PACKAGES.replace(
            "[deb]",
            """[[package.assets]]
source = "packaging/sysusers.conf"
dest = "/usr/lib/sysusers.d/example.conf"

[[package.assets]]
source = "packaging/tmpfiles.conf"
dest = "/usr/lib/tmpfiles.d/example.conf"

[deb]
""",
        )

    def systemd_spec(self, postinst=None):
        config = PACKAGES.replace(
            "[deb]",
            """[[package.assets]]
source = "packaging/sysusers.conf"
dest = "/usr/lib/sysusers.d/example.conf"

[[package.assets]]
source = "packaging/tmpfiles.conf"
dest = "/usr/lib/tmpfiles.d/example.conf"

[deb]
depends = ["libc6"]
"""
            + ('[deb.scripts]\npostinst = "packaging/postinst"\n' if postinst else ""),
        )
        files = {"packaging/postinst": postinst} if postinst else {}
        return package_spec(Project(self, config, files=files).config())

    def test_deb_applies_shipped_sysusers_and_tmpfiles(self):
        deb = self.systemd_spec()["deb"]

        self.assertEqual(
            deb["relations"]["Depends"],
            ["libc6", "systemd | systemd-standalone-sysusers | systemd-sysusers", "systemd | systemd-standalone-tmpfiles"],
        )
        postinst = deb["scripts"]["postinst"]
        self.assertTrue(postinst.startswith("#!/bin/sh\n"))
        self.assertIn('\n    systemd-sysusers ${DPKG_ROOT:+--root="$DPKG_ROOT"}\n', postinst)
        self.assertIn('systemd-tmpfiles ${DPKG_ROOT:+--root="$DPKG_ROOT"} --create example.conf\n', postinst)
        self.assertLess(postinst.index("systemd-sysusers"), postinst.index("systemd-tmpfiles"))

    def test_project_postinst_runs_after_the_systemd_hook(self):
        postinst = self.systemd_spec("#!/bin/sh -e\necho project\n")["deb"]["scripts"]["postinst"]

        self.assertTrue(postinst.startswith("#!/bin/sh -e\ncase "))
        self.assertTrue(postinst.endswith("esac\necho project\n"))

    def test_project_postinst_must_be_sh_to_take_the_hook(self):
        with self.assertRaisesRegex(RuntimeError, "deb.scripts.postinst: must start with #!/bin/sh"):
            self.systemd_spec("#!/bin/bash\necho project\n")

    def test_rpm_post_applies_sysusers_and_tmpfiles_before_project_post(self):
        config = self.systemd_config().replace("[rpm]", '[rpm.scripts]\npost = "post.sh"\n')
        rpm = package_spec(Project(self, config, files={"post.sh": "echo project\n"}).config())["rpm"]

        self.assertEqual(
            rpm["scriptlets"],
            "%post -p /bin/sh\nsystemd-sysusers\nsystemd-tmpfiles --create example.conf\necho project\n",
        )
        self.assertEqual(rpm["relations"]["Requires(post)"], ["/usr/bin/systemd-sysusers", "/usr/bin/systemd-tmpfiles"])

    def test_package_metadata_is_generated_from_the_project(self):
        config = PACKAGES.replace(
            'license = "MIT"',
            'license = "MIT"\nlicense_file = "LICENSE"\nhomepage = "https://example.com"\n'
            'long_description = """\nFirst paragraph.\n\nSecond paragraph."""',
        )
        files = {"LICENSE": "Copyright (c) Example\n\nPermission is granted.\n"}
        with patch.dict(os.environ, {"SOURCE_DATE_EPOCH": "1764633600"}):
            spec = package_spec(Project(self, config, files=files).config())
        deb, rpm = spec["deb"], spec["rpm"]

        self.assertEqual(deb["description"], "An example\n First paragraph.\n .\n Second paragraph.")
        self.assertEqual(
            deb["changelog"],
            "example (1.2.3) unstable; urgency=medium\n\n  * Release 1.2.3.\n\n"
            " -- Example <example@example.com>  Tue, 02 Dec 2025 00:00:00 +0000\n",
        )
        license = "License: MIT\n Copyright (c) Example\n .\n Permission is granted.\n"
        self.assertTrue(deb["copyright"].endswith(license))
        self.assertIn("Source: https://example.com\n", deb["copyright"])
        self.assertEqual(rpm["url"], "https://example.com")
        self.assertEqual(
            rpm["changelog"], "* Tue Dec 02 2025 Example <example@example.com> - 1.2.3-1\n- Release 1.2.3.\n"
        )

    def test_deb_description_is_the_synopsis_without_a_long_description(self):
        self.assertEqual(package_spec(Project(self, PACKAGES).config())["deb"]["description"], "An example")

    def test_rpm_scriptlets_keep_the_interpreter_and_escape_macros(self):
        config = PACKAGES.replace("[rpm]", '[rpm.scripts]\npost = "post.sh"\npreun = "preun.sh"\n')
        files = {"post.sh": "#!/bin/bash\necho 100%\n", "preun.sh": "echo bye\n"}
        scriptlets = package_spec(Project(self, config, files=files).config())["rpm"]["scriptlets"]

        self.assertEqual(scriptlets, "%post -p /bin/bash\necho 100%%\n\n%preun\necho bye\n")

    def build_archive(self, project, spec, directory):
        """Run package.py's tar builder in a fresh staging directory; return the archive bytes."""
        packager, output, staging = (Path(directory) / name for name in ("packager", "output", "staging"))
        for path in (packager, output, staging):
            path.mkdir()
        (packager / "package.py").write_bytes(PACKAGER.read_bytes())
        (packager / "package-spec.json").write_text(json.dumps(spec))
        script = (
            "import runpy, sys; module = runpy.run_path(sys.argv[1]);"
            "spec = __import__('json').loads(module['SPEC'].read_text());"
            "module['build_tar'](spec, spec['archs']['arm64'], __import__('pathlib').Path(sys.argv[2]))"
        )
        environment = {**os.environ, "PACKAGE_ROOT": str(project.root), "OUTPUT_DIR": str(output)}
        subprocess.run(
            [sys.executable, "-c", script, str(packager / "package.py"), str(staging)],
            env=environment,
            check=True,
            capture_output=True,
        )
        return (output / "example_1.2.3_linux_arm64.tar.gz").read_bytes()

    def test_packager_writes_a_reproducible_archive_named_by_the_spec(self):
        files = {
            "example": "#!/bin/sh\n",
            "docs/example.1": ".TH EXAMPLE 1\n",
            "share/themes/dark.css": "body {}\n",
        }
        project = Project(self, PACKAGES, files=files)
        spec = package_spec(project.config())
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            archive = self.build_archive(project, spec, first)
            (project.root / "example").touch()
            self.assertEqual(self.build_archive(project, spec, second), archive)

        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            members = {member.name: member for member in tar.getmembers()}
        self.assertIn("./usr/bin/example", members)
        self.assertIn("./usr/share/man/man1/example.1.gz", members)
        self.assertIn("./usr/share/example/themes/dark.css", members)
        metadata = {(member.mtime, member.uid, member.gid) for member in members.values()}
        self.assertEqual(metadata, {(spec["source_date_epoch"], 0, 0)})

if __name__ == "__main__":
    unittest.main()
