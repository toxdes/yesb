import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from yesb.config.model import LintOverride
from yesb.helpers import container, images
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


class HelperCodeTests(unittest.TestCase):
    def check(self, stdout, returncode=0):
        container.require_helper_code.cache_clear()
        self.addCleanup(container.require_helper_code.cache_clear)
        completed = subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")
        with patch.object(container.subprocess, "run", return_value=completed) as run:
            container.require_helper_code(IMAGE)
        return run.call_args.args[0]

    def test_accepts_a_helper_with_this_code(self):
        command = self.check(f"{images.code_hash()}\n")
        probe = subprocess.run([sys.executable, *command[-2:]], check=True, capture_output=True, text=True)
        self.assertEqual(probe.stdout.strip(), images.code_hash())

    def test_rejects_a_helper_with_other_code_or_without_yesb(self):
        for stdout, returncode in (("0" * 64 + "\n", 0), ("", 1)):
            with self.subTest(stdout=stdout), self.assertRaisesRegex(RuntimeError, "runs other helper code"):
                self.check(stdout, returncode)

    def test_default_images_run_this_code(self):
        self.assertEqual(
            images.DEFAULT_CODE,
            images.code_hash(),
            "helper code changed: push new deb and rpm helper images, then update DEFAULT_IMAGES and DEFAULT_CODE",
        )


if __name__ == "__main__":
    unittest.main()
