import contextlib
import io
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from support import Project

from yesb.cli import main
from yesb.plan import Change, Command, Plan
from yesb.publish import Target


class PlanAndPublishCommandTests(unittest.TestCase):
    def setUp(self):
        self.planned = []
        self.locked = []
        self.project = Project(self, "")
        self.changes = {"direct": Change.KEEP, "apt": Change.KEEP, "docker": Change.KEEP}
        self.blockers = {}

        def target(name, configured):
            def plan(context):
                self.planned.append(name)
                return Plan(name, [Command(name, ("true",), self.changes[name])], list(self.blockers.get(name, ())))

            def lock_key(config):
                self.locked.append(name)

            return Target(name, lambda _: configured, SimpleNamespace(plan=plan, lock_key=lock_key))

        self.targets = (target("direct", True), target("apt", False), target("docker", True))

    def run_cli(self, *argv):
        stderr, stdout = io.StringIO(), io.StringIO()
        with (
            patch("yesb.cli.TARGETS", self.targets),
            contextlib.redirect_stderr(stderr),
            contextlib.redirect_stdout(stdout),
        ):
            try:
                code = main(["-C", str(self.project.root), *argv])
            except SystemExit as exit:
                code = exit.code
        self.stdout = stdout.getvalue()
        return code, stderr.getvalue()

    def test_requires_targets_or_all(self):
        for command in ("plan", "publish"):
            self.assertEqual(self.run_cli(command)[0], 2)
            self.assertEqual(self.run_cli(command, "--all", "docker")[0], 2)
        self.assertEqual(self.planned, [])

    def test_all_selects_configured_targets_in_order(self):
        self.assertEqual(self.run_cli("publish", "--all")[0], 0)
        self.assertEqual(self.planned, ["direct", "docker"])
        self.assertEqual(self.locked, ["direct", "docker"])

    def test_named_targets_run_in_dependency_order(self):
        self.assertEqual(self.run_cli("publish", "docker", "direct")[0], 0)
        self.assertEqual(self.planned, ["direct", "docker"])

    def test_unconfigured_target_plans_nothing(self):
        code, stderr = self.run_cli("plan", "docker", "apt")
        self.assertEqual(code, 1)
        self.assertIn("not configured in release.toml: apt", stderr)
        self.assertEqual(self.planned, [])

    def test_plan_exit_status_reports_changes_and_blockers_without_locking(self):
        self.assertEqual(self.run_cli("plan", "--all")[0], 0)
        self.changes["docker"] = Change.ADD
        self.assertEqual(self.run_cli("plan", "--all")[0], 2)
        self.assertIn("docker\n  + docker", self.stdout)
        self.blockers["direct"] = ["already published elsewhere"]
        self.assertEqual(self.run_cli("plan", "--all")[0], 1)
        self.assertEqual(self.planned, ["direct", "docker"] * 3)
        self.assertEqual(self.locked, [])

    def test_publish_stops_at_a_blocked_plan(self):
        self.blockers["direct"] = ["partially published"]
        code, stderr = self.run_cli("publish", "--all")
        self.assertEqual(code, 1)
        self.assertIn("direct: plan is blocked: partially published", stderr)
        self.assertEqual(self.planned, ["direct"])

    def test_config_errors_exit_nonzero_with_each_problem(self):
        (self.project.root / "release.toml").write_text(
            (self.project.root / "release.toml").read_text() + "\n[dockr]\n"
        )
        code, stderr = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertIn("dockr: unknown key (did you mean 'docker'?)", stderr)


if __name__ == "__main__":
    unittest.main()
