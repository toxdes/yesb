import contextlib
import hashlib
import http.server
import io
import os
import re
import struct
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from support import MemoryBucket, Project

from yesb import apk, install
from yesb.build import package_spec
from yesb.config import ConfigError
from yesb.plan import Context, apply
from yesb.publish import apk as publisher

APK_PROJECT = """description = "An example"
maintainer = "Ex Ample <ex@example.com>"
license = "MIT"
homepage = "https://example.com"

[build]
platforms = ["linux/amd64"]

[packages.example.apk]
depends = ["so:libc.musl-x86_64.so.1"]

[bucket]
url = "https://packages.example.com"
origin = "repo_origin"

[repositories.apk]
from = "bucket"
"""


def elf(interpreter):
    """A minimal little-endian ELF64 file with one PT_INTERP program header."""
    path = interpreter.encode() + b"\0"
    header = b"\x7fELF\x02\x01\x01" + b"\0" * 9 + struct.pack("<HHIQQQIHHHHHH", 2, 62, 1, 0, 64, 0, 0, 64, 56, 1, 0, 0, 0)
    program = struct.pack("<IIQQQQQQ", 3, 4, 120, 0, 0, len(path), len(path), 1)
    return header + program + path


class ApkTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        key = self.tmp / "apk.rsa"
        subprocess.run(["openssl", "genrsa", "-out", str(key), "2048"], check=True, capture_output=True)
        environment = patch.dict(os.environ, {apk.KEY_ENV: str(key), "SOURCE_DATE_EPOCH": "1700000000"})
        environment.start()
        self.addCleanup(environment.stop)

    def build(self, project):
        """Build every apk of project into its dist/ from a small tree."""
        config = project.config()
        tree = self.tmp / "tree"
        (tree / "usr/bin").mkdir(parents=True, exist_ok=True)
        (tree / "usr/bin/example").write_bytes(b"#!/bin/sh\necho hi\n")
        (tree / "usr/bin/ex").unlink(missing_ok=True)
        (tree / "usr/bin/ex").symlink_to("example")
        output = project.root / "dist"
        output.mkdir(exist_ok=True)
        signer = apk.signer_from_env(config.origin)
        for package in config.having("apk"):
            spec = package_spec(config, package, {Path("/usr/bin/example")})
            for entry in spec["archs"].values():
                with tempfile.TemporaryDirectory() as workdir:
                    apk.build(spec, entry, tree, Path(workdir), output, signer)
        return config, signer

    def test_package_is_signed_with_the_data_hash_and_per_file_checksums(self):
        config, signer = self.build(Project(self, APK_PROJECT, version="2.3.4-rc1"))
        path = config.build.output_dir / config.artifacts["example.apk.amd64"].file
        self.assertEqual(path.name, "example-2.3.4_rc1-r0.x86_64.apk")
        package = path.read_bytes()

        streams = apk.gzip_streams(package)
        name, signature, control = apk.package_signature(package)
        self.assertEqual((len(streams), name), (3, "repo_origin.rsa.pub"))
        self.assertTrue(signer.verify(signature, control))
        for _, raw in streams[:2]:
            self.assertNotEqual(raw[-512:], b"\0" * 512, "signature and control tars must be cut")
        with tarfile.open(fileobj=io.BytesIO(streams[1][1])) as archive:
            info = archive.extractfile(".PKGINFO").read().decode()
        self.assertIn(f"datahash = {hashlib.sha256(streams[2][0]).hexdigest()}\n", info)
        self.assertIn("pkgver = 2.3.4_rc1-r0\n", info)
        self.assertIn("arch = x86_64\n", info)
        self.assertIn("depend = so:libc.musl-x86_64.so.1\n", info)
        with tarfile.open(fileobj=io.BytesIO(streams[2][1])) as archive:
            members = {member.name: member for member in archive.getmembers()}
        content = b"#!/bin/sh\necho hi\n"
        self.assertEqual(members["usr/bin/example"].pax_headers[apk.CHECKSUM], hashlib.sha1(content).hexdigest())
        self.assertEqual(members["usr/bin/ex"].linkname, "example")
        self.assertEqual({member.uid for member in members.values()}, {0})

        again, _ = self.build(Project(self, APK_PROJECT, version="2.3.4-rc1"))
        self.assertEqual((again.build.output_dir / path.name).read_bytes(), package)

    def test_publishing_keeps_other_projects_and_replaces_this_ones_old_version(self):
        bucket = MemoryBucket()
        other = APK_PROJECT.replace("[packages.example.apk]", '[packages.other]\nstage = "other"\ndescription = "Other"\n\n[packages.other.apk]')
        for toml, version in ((APK_PROJECT, "1.0.0"), (other, "5.0.0"), (APK_PROJECT, "1.1.0")):
            config, signer = self.build(Project(self, toml, version=version))
            context = Context(config, tempfile.mkdtemp(dir=self.tmp), bucket=bucket)
            plan = publisher.plan(context)
            self.assertEqual(plan.blockers, [])
            apply(plan, context)

        index = bucket.objects["alpine/x86_64/APKINDEX.tar.gz"]
        streams = apk.gzip_streams(index)
        with tarfile.open(fileobj=io.BytesIO(streams[0][1])) as archive:
            signature = archive.extractfile(".SIGN.RSA256.repo_origin.rsa.pub").read()
        self.assertTrue(signer.verify(signature, streams[1][0]))
        versions = [(fields["P"], fields["V"]) for _, fields in apk.read_index(index)]
        self.assertEqual(versions, [("example", "1.1.0-r0"), ("other", "5.0.0-r0")])
        self.assertNotIn("alpine/x86_64/example-1.0.0-r0.apk", bucket.objects)
        self.assertIn("alpine/x86_64/other-5.0.0-r0.apk", bucket.objects)
        self.assertEqual(bucket.objects["alpine/repo_origin.rsa.pub"], signer.public_key)

    def test_unsigned_packages_and_another_origin_block_publishing(self):
        bucket = MemoryBucket({"alpine/other_origin.rsa.pub": b"key"})
        with patch.dict(os.environ, {apk.KEY_ENV: ""}):
            config, _ = self.build(Project(self, APK_PROJECT))

        plan = publisher.plan(Context(config, self.tmp, bucket=bucket))

        self.assertEqual(len(plan.blockers), 2)
        self.assertIn("this repository's [bucket] origin is 'other_origin', not 'repo_origin'", plan.blockers[0])
        self.assertIn("not signed by APK_PRIVATE_KEY_FILE", plan.blockers[1])

    def test_glibc_binaries_are_found(self):
        tree = self.tmp / "glibc"
        (tree / "usr/bin").mkdir(parents=True)
        (tree / "usr/bin/dynamic").write_bytes(elf("/lib64/ld-linux-x86-64.so.2"))
        (tree / "usr/bin/musl").write_bytes(elf("/lib/ld-musl-x86_64.so.1"))
        (tree / "usr/bin/script").write_text("#!/bin/sh\n")
        self.assertEqual(apk.glibc_binaries(tree), ["/usr/bin/dynamic"])

    def test_config_rejects_versions_and_history_apk_cannot_use(self):
        cases = [
            (APK_PROJECT, "1.2.3-dev1", "packages.example.apk: version '1.2.3-dev1' is '1.2.3_dev1-r0' on Alpine, which apk rejects"),
            (APK_PROJECT.replace('from = "bucket"', 'from = "github"'), "1.2.3", "repositories.apk.from: must be bucket"),
            (APK_PROJECT + 'history = "github"\n', "1.2.3", "repositories.apk.history: must be bucket; github is supported for apt and rpm only"),
        ]
        for toml, version, message in cases:
            with self.subTest(message), self.assertRaisesRegex(ConfigError, message.replace("[", r"\[")):
                Project(self, toml, version=version).config()

    def test_serve_prints_urls_on_the_address_it_listens_on(self):
        config, _ = self.build(Project(self, APK_PROJECT))
        servers = []

        def stop(server):
            servers.append(server)
            raise KeyboardInterrupt

        with (
            patch.object(http.server.HTTPServer, "serve_forever", stop),
            patch.object(http.server.HTTPServer, "shutdown", lambda server: None),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            publisher.serve_repository(config, self.tmp / "serve")
        servers[0].server_close()
        host, port = servers[0].server_address
        urls = re.findall(r"http://[^/ ]+", out.getvalue())
        self.assertGreater(len(urls), 2)
        self.assertEqual(set(urls), {f"http://{host}:{port}"})

    def test_install_script_adds_the_repository_and_its_key(self):
        config = Project(self, APK_PROJECT + "\n[packages.example.install_script]\n").config()
        text = install.script(config, config.packages["example"])
        self.assertEqual(install.methods(config, config.packages["example"]), ["apk"])
        self.assertIn("APK_URL=https://packages.example.com/alpine\n", text)
        self.assertIn("APK_KEY=repo_origin.rsa.pub\n", text)
        function = text[text.index("apk_version() {"):]
        function = function[:function.index("\n}\n") + 3]
        result = subprocess.run(
            ["sh", "-c", function + "VERSION=2.3.4-rc1 APK_RELEASE=0 apk_version"],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(result.stdout, "2.3.4_rc1-r0\n")


if __name__ == "__main__":
    unittest.main()
