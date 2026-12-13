import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from yesb.signing import signer_from_env

RELEASE_BEFORE_KEY = 1577836800  # 2020-01-01


@unittest.skipUnless(shutil.which("gpg"), "requires gpg")
class SigningTimeTests(unittest.TestCase):
    def test_a_key_newer_than_the_release_signs_at_its_creation(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        environment = patch.dict(os.environ, {"GNUPGHOME": home.name, "GPG_KEY_ID": "t@example.com"})
        environment.start()
        self.addCleanup(environment.stop)
        subprocess.run(
            ["gpg", "--batch", "--quiet", "--passphrase", "", "--quick-gen-key", "Test <t@example.com>", "ed25519"],
            check=True,
            capture_output=True,
        )
        source = Path(home.name) / "data"
        source.write_bytes(b"release")
        signature = Path(home.name) / "data.sig"

        signature.write_bytes(signer_from_env(RELEASE_BEFORE_KEY).sign(source.read_bytes()))

        status = subprocess.run(
            ["gpg", "--batch", "--status-fd", "1", "--verify", str(signature), str(source)],
            capture_output=True, text=True, check=True,
        ).stdout
        listing = subprocess.run(
            ["gpg", "--batch", "--with-colons", "--list-secret-keys"], capture_output=True, text=True, check=True
        ).stdout
        created = next(line.split(":")[5] for line in listing.splitlines() if line.startswith("sec:"))
        validsig = next(line.split() for line in status.splitlines() if line.startswith("[GNUPG:] VALIDSIG "))
        self.assertEqual(validsig[4], created)
