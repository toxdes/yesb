import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from yesb import __version__
from yesb.config.model import LintOverride
from yesb.helpers import container
from yesb.lint import LINTIAN, NAMCAP, RPMLINT, Finding, unaccepted

IMAGE = "example/helper@sha256:" + "a" * 64


def run(linter, output, returncode=0):
    completed = subprocess.CompletedProcess(args=[], returncode=returncode, stdout=output, stderr="")
    with patch.object(container.subprocess, "run", return_value=completed) as docker:
        findings = linter.run(IMAGE, Path("/dist/example.pkg"), "example.pkg")
    return findings, docker.call_args.args[0]


class LinterTests(unittest.TestCase):
    def test_lintian_reports_errors_and_warnings_only(self):
        findings, command = run(
            LINTIAN,
            "E: example: no-copyright-file\n"
            "W: example: binary-without-manpage [usr/bin/example]\n"
            "I: example: hardening-no-bindnow [usr/bin/example]\n",
        )

        self.assertEqual(
            findings,
            [
                Finding("lintian", "example.pkg", "E", "no-copyright-file", ""),
                Finding("lintian", "example.pkg", "W", "binary-without-manpage", " [usr/bin/example]"),
            ],
        )
        self.assertIn("--network=none", command)
        self.assertEqual(command[command.index("--entrypoint") + 1], "lintian")
        self.assertEqual(command[-3:], ["--fail-on", "none", "/input/example.pkg"])

    def test_rpmlint_error_exit_still_parses(self):
        findings, _ = run(RPMLINT, "example.x86_64: E: no-changelogname-tag\n 1 packages checked\n", returncode=64)

        self.assertEqual([finding.tag for finding in findings], ["no-changelogname-tag"])

    def test_namcap_machine_output(self):
        findings, _ = run(NAMCAP, "PKGBUILD (example-bin) W: missing-maintainer\n")

        self.assertEqual(str(findings[0]), "namcap: example.pkg: W: missing-maintainer")

    def test_tool_failure_is_an_error_not_a_pass(self):
        with self.assertRaisesRegex(RuntimeError, "lintian failed on example.pkg"):
            run(LINTIAN, "", returncode=2)


class OverrideTests(unittest.TestCase):
    def test_overrides_accept_tags_and_report_stale_entries(self):
        findings = [
            Finding("rpmlint", "a.rpm", "W", "tmpfile-not-in-filelist", ""),
            Finding("lintian", "a.deb", "W", "tmpfile-not-in-filelist", ""),
        ]
        used = LintOverride("rpmlint", "tmpfile-not-in-filelist", "created on install")
        stale = LintOverride("rpmlint", "no-url-tag", "fixed")
        idle = LintOverride("namcap", "missing-maintainer", "namcap did not run")

        remaining, unused = unaccepted(findings, (used, stale, idle), {"lintian", "rpmlint"})

        self.assertEqual(remaining, [findings[1]])
        self.assertEqual(unused, [stale])


class HelperVersionTests(unittest.TestCase):
    def check(self, stdout, returncode=0):
        container.require_helper_version.cache_clear()
        self.addCleanup(container.require_helper_version.cache_clear)
        completed = subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")
        with patch.object(container.subprocess, "run", return_value=completed):
            container.require_helper_version(IMAGE)

    def test_accepts_a_helper_from_this_version(self):
        self.check(f"{__version__}\n")

    def test_rejects_a_helper_from_another_version_or_without_yesb(self):
        with self.assertRaisesRegex(RuntimeError, f"has 0.0.1, this is yesb {__version__}; rebuild it"):
            self.check("0.0.1\n")
        with self.assertRaisesRegex(RuntimeError, f"has no yesb, this is yesb {__version__}"):
            self.check("", returncode=1)


if __name__ == "__main__":
    unittest.main()
