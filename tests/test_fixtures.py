"""Build and lint the fixture projects; every package must lint clean.

Opt in by naming pinned helper images built from docker/*-helper.Dockerfile:
YESB_TEST_APT_HELPER, YESB_TEST_RPM_HELPER, and YESB_TEST_AUR_HELPER.
"""

import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from yesb import __version__
from yesb.cli import main

FIXTURES = Path(__file__).with_name("fixtures")
HELPERS = {
    "deb": os.environ.get("YESB_TEST_APT_HELPER"),
    "rpm": os.environ.get("YESB_TEST_RPM_HELPER"),
    "aur": os.environ.get("YESB_TEST_AUR_HELPER"),
}


def configure(release, helpers):
    """Pin the running yesb and point every helper image at the test images."""
    text = re.sub(r'^yesb = ".*"$', f'yesb = "{__version__}"', release.read_text(), count=1, flags=re.M)
    text = text.replace("[deb]\n", f'[deb]\nhelper_image = "{helpers["deb"]}"\n')
    text = text.replace("[rpm]\n", f'[rpm]\nhelper_image = "{helpers["rpm"]}"\n')
    text = re.sub(r'srcinfo_helper_image = ".*"', f'srcinfo_helper_image = "{helpers["aur"]}"', text)
    release.write_text(text)


@unittest.skipUnless(all(HELPERS.values()), "set YESB_TEST_APT_HELPER, YESB_TEST_RPM_HELPER, YESB_TEST_AUR_HELPER")
class FixtureTests(unittest.TestCase):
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
