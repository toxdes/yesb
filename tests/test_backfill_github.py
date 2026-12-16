import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts.migrations import backfill_github as tool

CONFIG = """
[project]
repository = "https://github.com/example/tool"
version_file = "version.txt"
[hosting]
public_base_url = "https://downloads.example.org"
release_prefix = "old"
[[release.artifacts]]
name = "tool-{version}.zip"
[[release.artifacts]]
name = "tool-{version}.tar.gz"
"""
TAG = "v1.2.3"
ZIP = "tool-1.2.3.zip"
TAR = "tool-1.2.3.tar.gz"
DIGEST = "sha256:" + "a" * 64


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = self.enterContext(patch.object(tool, "output", side_effect=self.fixture))
        self.snapshot = self.enterContext(patch.object(tool, "snapshot", return_value=({"id": 1}, {})))
        self.verify = self.enterContext(patch.object(tool, "verify", return_value=DIGEST))
        self.upload = self.enterContext(patch.object(subprocess, "run"))
        self.upload.return_value.returncode = 0
        self.report = {"assets": {}}

    def fixture(self, *args):
        return {
            "origin": "git@github.com:example/tool.git",
            "--sort=version:refname": "nightly\nv1.2.3\nv1.2.4-rc1\nv1.2.4",
            "abc:release.toml": CONFIG,
            "abc:version.txt": "1.2.3",
        }.get(args[-1], "abc")

    def apply(self, *exclude):
        tool.backfill("example/tool", TAG, set(exclude), True, self.root, self.report)

    def test_bulk_dry_run_reports_each_tag(self):
        with redirect_stdout(io.StringIO()) as stream:
            status = tool.main(["--all-tags", "--json", "--exclude", f"{TAG}:{ZIP}"])
        self.assertEqual(status, 1)
        report = json.loads(stream.getvalue())
        self.assertEqual(report["repository"], "example/tool")
        first, second = report["releases"]
        self.assertEqual(first["excluded"], [ZIP])
        self.assertEqual(first["assets"][TAR]["status"], "missing")
        self.assertIn("disagree", second["error"])
        self.verify.assert_called_once()
        self.assertEqual(self.verify.call_args.args[1], "https://downloads.example.org/old/")
        self.upload.assert_not_called()

    def test_notes_preview_and_update_with_existing_assets(self):
        (self.root / f"{TAG}.md").write_text("New notes\n")
        assets = {ZIP: DIGEST, TAR: DIGEST}
        before = ({"id": 1, "body": "Old notes\n"}, assets)
        after = ({"id": 1, "body": "New notes\n"}, assets)
        self.snapshot.side_effect = [before, before, before, after, after]
        args = (self.root, self.report, self.root)
        tool.backfill("example/tool", TAG, set(), False, *args)
        self.assertIn("+New notes", self.report["notes"]["diff"])
        self.upload.assert_not_called()
        tool.backfill("example/tool", TAG, set(), True, *args)
        self.assertEqual(self.report["notes"]["status"], "updated")
        self.assertIn("PATCH", self.upload.call_args.args[0])
        self.assertEqual(json.loads(self.upload.call_args.kwargs["input"]), {"body": "New notes\n"})
        tool.backfill("example/tool", TAG, set(), True, *args)
        self.upload.assert_called_once()

    def test_diff_separates_unterminated_lines(self):
        diff = tool.notes_diff(TAG, "Old", "New")
        self.assertIn("-Old\n", diff)
        self.assertIn("+New\n", diff)

    def test_notes_wait_for_verified_assets(self):
        (self.root / f"{TAG}.md").write_text("New")
        before = ({"id": 1, "body": "Old"}, {})
        assets = {ZIP: DIGEST, TAR: DIGEST}
        self.snapshot.side_effect = [
            before, before, (before[0], assets), ({"id": 1, "body": "New"}, assets)
        ]
        tool.backfill("example/tool", TAG, set(), True, self.root, self.report, self.root)
        upload, edit = self.upload.call_args_list
        self.assertIn("upload", upload.args[0])
        self.assertIn("PATCH", edit.args[0])
        self.assertEqual(self.report["notes"]["status"], "updated")

    def test_blank_notes_block_upload(self):
        (self.root / f"{TAG}.md").write_text(" ")
        with self.assertRaisesRegex(ValueError, "empty release notes"):
            tool.backfill("example/tool", TAG, set(), True, self.root, self.report, self.root)
        self.upload.assert_not_called()

    def test_failed_upload_skips_notes(self):
        (self.root / f"{TAG}.md").write_text("New")
        self.snapshot.return_value = ({"id": 1, "body": "Old"}, {})
        with self.assertRaisesRegex(ValueError, "incomplete upload"):
            tool.backfill("example/tool", TAG, set(), True, self.root, self.report, self.root)
        self.upload.assert_called_once()
        self.assertIn("upload", self.upload.call_args.args[0])

    def test_resume_uploads_only_missing(self):
        before = ({"id": 1}, {ZIP: DIGEST})
        after = ({"id": 1}, {ZIP: DIGEST, TAR: DIGEST})
        self.snapshot.side_effect = [before, before, after, after]
        self.apply()
        self.assertEqual(self.report["assets"][TAR]["status"], "uploaded")
        self.assertEqual(self.upload.call_args.args[0],
                         ["gh", "release", "upload", TAG, "--repo", "github.com/example/tool", self.root / TAR])
        self.apply()
        self.upload.assert_called_once()

    def test_conflict_blocks_entire_tag(self):
        self.snapshot.return_value = ({"id": 1}, {ZIP: None})
        with self.assertRaisesRegex(ValueError, "verification"):
            self.apply()
        self.upload.assert_not_called()

    def test_changed_release_blocks_upload(self):
        self.snapshot.side_effect = [({"id": 1}, {}), ({"id": 2}, {})]
        with self.assertRaisesRegex(ValueError, "changed"):
            self.apply()
        self.upload.assert_not_called()

    def test_partial_upload_reports_verified_and_failed_assets(self):
        before = ({"id": 1}, {})
        self.snapshot.side_effect = [before, before, ({"id": 1}, {ZIP: DIGEST, TAR: "wrong"})]
        self.upload.return_value.returncode = 1
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.apply()
        self.assertEqual(self.report["assets"][ZIP]["status"], "uploaded")
        self.assertEqual(self.report["assets"][TAR]["status"], "blocked")

    def test_unknown_exclusion_fails(self):
        with self.assertRaisesRegex(ValueError, "exclusion"):
            self.apply("other")
        self.upload.assert_not_called()

    def test_unsafe_name_and_repository_mismatch(self):
        with self.assertRaisesRegex(ValueError, "repository"):
            tool.manifest("example/other", TAG, "abc")
        self.output.side_effect = ["abc", CONFIG.replace("tool-{version}", "../tool-{version}"), "1.2.3"]
        with self.assertRaisesRegex(ValueError, "artifact"):
            self.apply()
        self.verify.assert_not_called()


class VerificationTests(unittest.TestCase):
    def test_download_hash_and_sidecar_name(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(subprocess, "run"), patch.object(tool, "output") as output:
            path = Path(directory) / ZIP
            path.write_bytes(b"fixture")
            digest = hashlib.sha256(b"fixture").hexdigest()
            output.return_value = f"{digest}  {ZIP}"
            self.assertEqual(tool.verify(path, "https://example.org/"), "sha256:" + digest)
            path.write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                tool.verify(path, "https://example.org/")
            output.return_value = f"{digest}  other.zip"
            with self.assertRaisesRegex(ValueError, "invalid checksum"):
                tool.verify(path, "https://example.org/")

    def test_remote_commit_mismatch(self):
        release = dict(tag_name=TAG, draft=False, immutable=False, prerelease=False)
        with patch.object(tool, "output", side_effect=[json.dumps(release), '{"sha":"other"}']):
            with self.assertRaisesRegex(ValueError, "commits differ"):
                tool.snapshot("example/tool", TAG, "abc")
