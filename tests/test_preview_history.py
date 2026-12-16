import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from scripts.migrations.preview_history import checked_files, history_stanza


class HistoryPreviewTests(unittest.TestCase):
    def setUp(self):
        self.config = SimpleNamespace(project=SimpleNamespace(version="1.2.3"),
                                      github=SimpleNamespace(repository="org/project", tag_for=lambda v: "v" + v))
        self.files = {"tool_1.2.2_amd64.deb": (None, "1.2.2", "tool", "amd64", "abc")}
        self.stanza = ("Package: tool\nVersion: 1.2.2\nArchitecture: amd64\nSHA256: abc\n"
                       "Filename: pool/main/t/tool/tool_1.2.2_amd64.deb")

    def test_history_keeps_pool_and_tag(self):
        result = history_stanza(self.stanza, self.config, self.files)
        self.assertEqual(result, self.stanza.replace("pool/main/t/tool", "pool/gh/project/v1.2.2"))

    def test_reject_inconsistent_metadata(self):
        for value in ("tool", "1.2.2", "amd64", "abc"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                history_stanza(self.stanza.replace(value, "wrong", 1), self.config, self.files)

    def test_reject_future_or_unsafe_version_before_network(self):
        for version in ("1.10.0", "../1.0.0"):
            with self.assertRaises(ValueError):
                checked_files(self.config, Mock(), {}, {"1.2.3", version})
