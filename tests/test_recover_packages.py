import io
import tarfile
import tempfile
import unittest
from pathlib import Path

from scripts.migrations import recover_packages as recovery


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.archive = Path(self.enterContext(tempfile.TemporaryDirectory())) / "tool.tar.gz"
        self.binary = b"\x7fELF\x02\x01" + bytes(12) + b"\x3e\x00"

    def write(self, *types):
        with tarfile.open(self.archive, "w:gz") as archive:
            for kind in types:
                item = tarfile.TarInfo("./usr/bin/tool")
                item.mode = 0o755
                item.type = kind
                item.size = len(self.binary) if item.isfile() else 0
                archive.addfile(item, io.BytesIO(self.binary))

    def test_extract_only_expected_architecture(self):
        self.write(tarfile.REGTYPE)
        self.assertEqual(recovery.extract(self.archive, "tool", "amd64"), self.binary)
        with self.assertRaisesRegex(ValueError, "architecture"):
            recovery.extract(self.archive, "tool", "arm64")

    def test_reject_missing_duplicate_and_link(self):
        for types in [(), (tarfile.REGTYPE,) * 2, (tarfile.SYMTYPE,)]:
            with self.subTest(types=types), self.assertRaisesRegex(ValueError, "regular file"):
                self.write(*types)
                recovery.extract(self.archive, "tool", "amd64")

    def test_reject_unsafe_names(self):
        for name in ["../bin", "/bin", "-option", "foo/bar", ""]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                recovery.filename(name)

    def test_reject_unverified_tag(self):
        with self.assertRaisesRegex(ValueError, "invalid release"):
            recovery.recover({"tag": "nightly"}, "amd64", None, {}, None, None)
