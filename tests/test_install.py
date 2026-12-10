import functools
import hashlib
import http.server
import io
import os
import shutil
import subprocess
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path

from support import Project

from yesb import install
from yesb.config import ConfigError

REPOS = """description = "An example"
maintainer = "Ex Ample <ex@example.com>"
license = "MIT"

[build]
platforms = ["linux/amd64"]

[packages.example.deb]

[packages.example.rpm]

[packages.example.archive]

[bucket]
url = "https://packages.example.com/"
origin = "example"
artifacts = ["archive"]

[repositories.apt]
from = "bucket"

[repositories.rpm]
from = "bucket"

[packages.example.homebrew]
tap = "o/tap"
from = "bucket"
formula = "example"
remote = "git@github.com:o/homebrew-tap.git"

[packages.example.homebrew.archives]
macos = "example.archive.amd64"

[packages.example.install_script]
from = "bucket"
"""

GITHUB = """
[build]
platforms = ["linux/amd64"]

[packages.example.archive]

[github]
repository = "o/example"
tag = "release-{version}-final"
artifacts = ["archive"]

[packages.example.install_script]
from = "github"
"""


def tarball(files):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(content))
    return data.getvalue()


class ScriptTests(unittest.TestCase):
    def test_lists_every_method_and_where_it_downloads_from(self):
        text = install.script(config := Project(self, REPOS).config(), config.packages["example"])

        self.assertIn("--method apt|rpm|tar", text)
        self.assertIn("APT_URL=https://packages.example.com/apt\n", text)
        self.assertIn("RPM_URL=https://packages.example.com/rpm\n", text)
        self.assertIn("TAR_RELEASES=https://packages.example.com/releases\n", text)
        self.assertIn("BREW=o/tap/example\n", text)
        self.assertIn("VERSION=${EXAMPLE_VERSION:-}\n", text)
        self.assertIn("ORIGIN=example\nLABEL=example\n", text)

    def test_github_downloads_split_the_tag_around_the_version(self):
        text = install.script(config := Project(self, GITHUB).config(), config.packages["example"])

        self.assertIn("--method tar]", text)
        self.assertIn("GITHUB_REPOSITORY=o/example\n", text)
        self.assertIn("TAG_PREFIX=release-\n", text)
        self.assertIn("TAG_SUFFIX=-final\n", text)
        self.assertIn("TAR_RELEASES=''\n", text)

    def test_runs_nothing_until_the_last_line(self):
        text = install.script(config := Project(self, REPOS).config(), config.packages["example"])

        self.assertTrue(text.endswith('\n}\n\nmain "$@"\n'))
        for cut in range(200, len(text) - 1, 200):
            result = subprocess.run(["sh"], input=text[:cut], capture_output=True, text=True, check=False)
            self.assertNotIn("install:", result.stderr, cut)
            self.assertEqual(result.stdout, "", cut)

    def test_needs_a_method(self):
        with self.assertRaisesRegex(ConfigError, r"install_script: needs a \[repositories.<target>\]"):
            Project(self, "\n[packages.example.install_script]\n").config()


@unittest.skipUnless(shutil.which("curl"), "needs curl")
class TarballTests(unittest.TestCase):
    """Run the generated script's tarball method against a local server."""

    def serve(self, files):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        for name, content in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(content)
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=root)
        handler.log_message = lambda *args: None
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def run_script(self, files, *args, env=None):
        url = self.serve(files)
        config = Project(self, '\n[build]\nplatforms = ["linux/amd64"]\n\n[packages.example.archive]\n\n[bucket]\nurl = "https://packages.example.com"\nartifacts = ["archive"]\n'
                         '\n[packages.example.install_script]\nfrom = "bucket"\n').config()
        script = install.script(config, config.packages["example"]).replace("https://packages.example.com", url)
        prefix = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, prefix)
        result = subprocess.run(
            ["sh", "-s", "--", "--method", "tar", "--prefix", str(prefix), *args],
            input=script, capture_output=True, text=True, check=False, env={**os.environ, **(env or {})},
        )
        return result, prefix

    def published(self, version, archive):
        file = f"example_{version}_linux_amd64.tar.gz"
        checksum = hashlib.sha256(archive).hexdigest()
        return {f"releases/{file}": archive, f"releases/{file}.sha256": f"{checksum}  {file}\n".encode()}

    @unittest.skipUnless(subprocess.run(["uname", "-m"], capture_output=True, text=True).stdout.strip()
                         in ("x86_64", "amd64"), "needs an amd64 host")
    def test_installs_the_latest_version_and_a_pinned_one(self):
        new = tarball({"usr/bin/example": b"#!/bin/sh\necho 2\n"})
        old = tarball({"usr/bin/example": b"#!/bin/sh\necho 1\n"})
        files = {**self.published("2.0", new), **self.published("1.0", old), "releases/example.latest": b"2.0\n"}

        latest, prefix = self.run_script(files)
        pinned, pinned_prefix = self.run_script(files, env={"EXAMPLE_VERSION": "1.0"})

        self.assertEqual(latest.returncode, 0, latest.stderr)
        self.assertIn("Installed example 2.0", latest.stdout)
        self.assertEqual((prefix / "bin/example").read_bytes(), b"#!/bin/sh\necho 2\n")
        self.assertEqual(pinned.returncode, 0, pinned.stderr)
        self.assertEqual((pinned_prefix / "bin/example").read_bytes(), b"#!/bin/sh\necho 1\n")

    @unittest.skipUnless(subprocess.run(["uname", "-m"], capture_output=True, text=True).stdout.strip()
                         in ("x86_64", "amd64"), "needs an amd64 host")
    def test_refuses_a_tarball_with_the_wrong_checksum(self):
        files = self.published("2.0", tarball({"usr/bin/example": b"good"}))
        files["releases/example_2.0_linux_amd64.tar.gz"] = tarball({"usr/bin/example": b"evil"})

        result, prefix = self.run_script(files, "--version", "2.0")

        self.assertEqual(result.returncode, 1)
        self.assertIn("checksum mismatch", result.stderr)
        self.assertFalse((prefix / "bin").exists())


if __name__ == "__main__":
    unittest.main()
