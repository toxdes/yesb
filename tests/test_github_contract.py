"""The GitHub client against a real sandbox repository.

Opt in with YESB_TEST_GITHUB_REPO=<owner>/<repo> and GH_TOKEN or GITHUB_TOKEN.
Creates a release with a unique tag at the default branch, then deletes both.
"""

import hashlib
import os
import tempfile
import time
import unittest
from pathlib import Path

from yesb.github import API, GitHub

REPOSITORY = os.environ.get("YESB_TEST_GITHUB_REPO")


@unittest.skipUnless(REPOSITORY, "set YESB_TEST_GITHUB_REPO and GH_TOKEN")
class GitHubContractTests(unittest.TestCase):
    def setUp(self):
        self.github = GitHub.from_env(REPOSITORY)
        self.tag = f"yesb-contract-{int(time.time())}"
        branch = self.github._json("GET", f"/branches/{self.github._json('GET', '')['default_branch']}")
        self.commit = branch["commit"]["sha"]
        self.addCleanup(self.delete)

    def delete(self):
        release = self.github._json("GET", f"/releases/tags/{self.tag}")
        if release is not None:
            self.github._request("DELETE", f"{API}/repos/{REPOSITORY}/releases/{release['id']}")
        if self.github.has_tag(self.tag):
            self.github._request("DELETE", f"{API}/repos/{REPOSITORY}/git/refs/tags/{self.tag}")

    def test_creates_a_tagged_release_and_reports_uploaded_digests(self):
        self.assertTrue(self.github.has_commit(self.commit))
        self.assertFalse(self.github.has_tag(self.tag))
        self.assertIsNone(self.github.assets(self.tag, {"example.txt"}))

        self.github.create_release(self.tag, self.commit)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "example.txt"
            path.write_text("contract\n")
            self.github.upload_asset(self.tag, path)

        self.assertTrue(self.github.has_tag(self.tag))
        self.assertEqual(
            self.github.assets(self.tag, {"example.txt", "absent"}),
            {"example.txt": hashlib.sha256(b"contract\n").hexdigest()},
        )
