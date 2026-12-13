"""Build and lint the fixture projects; every package must lint clean.

Opt in by naming pinned helper images built from docker/*-helper.Dockerfile:
YESB_TEST_APT_HELPER, YESB_TEST_RPM_HELPER, and YESB_TEST_AUR_HELPER.
RPMs are signed with a new key, dated before the key existed.
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from yesb import __version__
from yesb.cli import main

FIXTURES = Path(__file__).with_name("fixtures")
HELPERS = {
    "deb": os.environ.get("YESB_TEST_APT_HELPER"),
    "rpm": os.environ.get("YESB_TEST_RPM_HELPER"),
    "aur": os.environ.get("YESB_TEST_AUR_HELPER"),
}


# [helper_images] keys and the HELPERS entry each takes.
HELPER_KEYS = {"apt": "deb", "rpm": "rpm", "aur": "aur"}


def configure(release, helpers):
    """Pin the running yesb and point every helper image at the test images."""
    text = re.sub(r'^yesb = ".*"$', f'yesb = "{__version__}"', release.read_text(), count=1, flags=re.M)
    text = re.sub(r"^\[helper_images\]\n(?:\w+ = .*\n)*", "", text, flags=re.M)
    text += "\n[helper_images]\n" + "".join(f'{name} = "{helpers[key]}"\n' for name, key in HELPER_KEYS.items())
    release.write_text(text)


@unittest.skipUnless(all(HELPERS.values()), "set YESB_TEST_APT_HELPER, YESB_TEST_RPM_HELPER, YESB_TEST_AUR_HELPER")
class FixtureTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        environment = {"GNUPGHOME": home.name, "GPG_KEY_ID": "t@example.com", "SOURCE_DATE_EPOCH": "1577836800"}
        patcher = patch.dict(os.environ, environment)
        patcher.start()
        self.addCleanup(patcher.stop)
        subprocess.run(
            ["gpg", "--batch", "--quiet", "--passphrase", "", "--quick-gen-key", "Test <t@example.com>", "ed25519"],
            check=True,
            capture_output=True,
        )

    def test_fixtures_build_and_lint_clean(self):
        for fixture in sorted(path for path in FIXTURES.iterdir() if path.is_dir()):
            with self.subTest(fixture.name), tempfile.TemporaryDirectory() as directory:
                project = Path(directory) / fixture.name
                shutil.copytree(fixture, project)
                configure(project / "release.toml", HELPERS)

                self.assertEqual(main(["-C", str(project), "build"]), 0)
                self.assertEqual(main(["-C", str(project), "lint"]), 0)


if __name__ == "__main__":
    unittest.main()
