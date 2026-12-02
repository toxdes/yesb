import contextlib
import io
import unittest
from unittest.mock import patch

from support import Project

from yesb.cli import main
from yesb.publish import Target


class PublishCommandTests(unittest.TestCase):
    def setUp(self):
        self.published = []
        self.project = Project(self, "")

        def target(name, configured, supports_dry_run=True):
            return Target(
                name,
                lambda _: configured,
                lambda _config, options: self.published.append((name, options.dry_run)),
                supports_dry_run,
            )

        self.targets = (target("direct", True, False), target("apt", False), target("docker", True))

    def run_cli(self, *argv):
        stderr = io.StringIO()
        with (
            patch("yesb.cli.TARGETS", self.targets),
            contextlib.redirect_stderr(stderr),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            try:
                code = main(["-C", str(self.project.root), *argv])
            except SystemExit as exit:
                code = exit.code
        return code, stderr.getvalue()

    def test_requires_targets_or_all(self):
        self.assertEqual(self.run_cli("publish")[0], 2)
        self.assertEqual(self.run_cli("publish", "--all", "docker")[0], 2)
        self.assertEqual(self.published, [])

    def test_all_publishes_configured_targets_in_order(self):
        self.assertEqual(self.run_cli("publish", "--all")[0], 0)
        self.assertEqual(self.published, [("direct", False), ("docker", False)])

    def test_named_targets_publish_in_dependency_order(self):
        self.assertEqual(self.run_cli("publish", "docker", "direct")[0], 0)
        self.assertEqual(self.published, [("direct", False), ("docker", False)])

    def test_unconfigured_target_publishes_nothing(self):
        code, stderr = self.run_cli("publish", "docker", "apt")
        self.assertEqual(code, 1)
        self.assertIn("not configured in release.toml: apt", stderr)
        self.assertEqual(self.published, [])

    def test_dry_run_requires_support_from_every_target(self):
        code, stderr = self.run_cli("publish", "--all", "--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("--dry-run is not supported by: direct", stderr)
        self.assertEqual(self.run_cli("publish", "docker", "--dry-run")[0], 0)
        self.assertEqual(self.published, [("docker", True)])

    def test_config_errors_exit_nonzero_with_each_problem(self):
        (self.project.root / "release.toml").write_text(
            (self.project.root / "release.toml").read_text() + "\n[dockr]\n"
        )
        code, stderr = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertIn("dockr: unknown key (did you mean 'docker'?)", stderr)


if __name__ == "__main__":
    unittest.main()
