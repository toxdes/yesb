import contextlib
import io
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from support import Project

from yesb.cli import main
from yesb.config.model import Arch
from yesb.plan import Change, Command, Plan
from yesb.publish import Target


class PlanAndPublishCommandTests(unittest.TestCase):
    def setUp(self):
        self.planned = []
        self.locked = []
        self.project = Project(self, "")
        self.changes = {"bucket": Change.KEEP, "apt": Change.KEEP, "docker": Change.KEEP}
        self.blockers = {}

        def target(name, configured):
            def plan(context):
                self.planned.append(name)
                return Plan(name, [Command(name, ("true",), self.changes[name])], list(self.blockers.get(name, ())))

            def lock_key(config):
                self.locked.append(name)

            return Target(name, lambda _: configured, SimpleNamespace(plan=plan, lock_key=lock_key))

        self.targets = (target("bucket", True), target("apt", False), target("docker", True))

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
        self.assertEqual(self.planned, ["bucket", "docker"])
        self.assertEqual(self.locked, ["bucket", "docker"])

    def test_named_targets_run_in_dependency_order(self):
        self.assertEqual(self.run_cli("publish", "docker", "bucket")[0], 0)
        self.assertEqual(self.planned, ["bucket", "docker"])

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
        self.blockers["bucket"] = ["already published elsewhere"]
        self.assertEqual(self.run_cli("plan", "--all")[0], 1)
        self.assertEqual(self.planned, ["bucket", "docker"] * 3)
        self.assertEqual(self.locked, [])

    def test_publish_stops_at_a_blocked_plan(self):
        self.blockers["bucket"] = ["partially published"]
        code, stderr = self.run_cli("publish", "--all")
        self.assertEqual(code, 1)
        self.assertIn("bucket: plan is blocked: partially published", stderr)
        self.assertEqual(self.planned, ["bucket"])

    def test_config_errors_exit_nonzero_with_each_problem(self):
        (self.project.root / "release.toml").write_text(
            (self.project.root / "release.toml").read_text() + "\n[dockr]\n"
        )
        code, stderr = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertIn("dockr: unknown key (did you mean 'docker'?)", stderr)



class ConfigCommandTests(unittest.TestCase):
    TOML = """description = "An example"
maintainer = "Example <example@example.com>"
license = "MIT"

[build]
platforms = ["linux/amd64"]

[packages.example.deb]

[bucket]
url = "https://packages.example.com"
origin = "repo_origin"

[repositories.apt]
from = "bucket"
suite = "main"

[[lint.overrides]]
tool = "lintian"
tag = "some-tag"
reason = "a reason"
"""

    def show(self, project):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            self.assertEqual(main(["-C", str(project.root), "config"]), 0)
        return stdout.getvalue()

    def test_prints_every_default_marked_and_what_the_file_sets_unmarked(self):
        output = self.show(Project(self, self.TOML))
        for line in (
            'suite = "main"\n',
            'origin = "repo_origin"\n',
            'component = "main"  # default\n',
            'prefix = "releases"  # default\n',
            'dockerfile = "Dockerfile"  # default\n',
            '[[lint.overrides]]\ntool = "lintian"\n',
        ):
            self.assertIn(line, output)
        self.assertNotIn("[lint]\n", output)

    def test_the_output_is_a_release_toml_for_the_same_config(self):
        project = Project(self, self.TOML)
        before = project.config()
        (project.root / "release.toml").write_text(self.show(project))
        self.assertEqual(project.config(), before)


CHECK_PROJECT = f"""description = "An example"
maintainer = "Example <example@example.com>"
license = "MIT"

[build]
platforms = ["linux/arm64", "linux/amd64"]

[packages.example.rpm]

[packages.example.apk]

[bucket]
url = "https://packages.example.com"
origin = "example"

[repositories.rpm]
from = "bucket"

[repositories.apk]
from = "bucket"
"""


@unittest.skipUnless(shutil.which("gpg"), "requires gpg")
class CheckCommandTests(unittest.TestCase):
    def setUp(self):
        self.project = Project(self, CHECK_PROJECT)
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        environment = patch.dict(os.environ, {"GNUPGHOME": home.name})
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("GPG_KEY_ID", "APK_PRIVATE_KEY_FILE"):
            os.environ.pop(name, None)
        self.tools, self.platforms = [], []

    def run_cli(self, **env):
        stderr, stdout = io.StringIO(), io.StringIO()
        with (
            patch.dict(os.environ, env),
            patch("yesb.cli.check_tools", lambda *tools: self.tools.extend(tools)),
            patch("yesb.cli.require_buildx", self.platforms.extend),
            contextlib.redirect_stderr(stderr),
            contextlib.redirect_stdout(stdout),
        ):
            code = main(["-C", str(self.project.root), "check"])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_checks_tools_and_platforms_and_warns_about_unset_keys(self):
        code, stdout, stderr = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(self.tools, ["docker", "gpg", "openssl"])
        self.assertEqual(self.platforms, [Arch.AMD64, Arch.ARM64])
        self.assertEqual(
            stderr,
            "warning: GPG_KEY_ID is unset: RPMs and repositories are unsigned\n"
            "warning: APK_PRIVATE_KEY_FILE is unset: apks are unsigned and cannot be published\n",
        )
        self.assertIn("example 1.2.3: ok\n", stdout)

    def test_keys_that_are_set_must_be_usable(self):
        cases = [
            ({"GPG_KEY_ID": "missing@example.com"}, "error: no private signing key matches GPG_KEY_ID\n"),
            ({"APK_PRIVATE_KEY_FILE": "/nonexistent/apk.rsa"}, "not a file: /nonexistent/apk.rsa"),
        ]
        for env, message in cases:
            with self.subTest(message):
                code, _, stderr = self.run_cli(**env)
                self.assertEqual(code, 1)
                self.assertIn(message, stderr)


if __name__ == "__main__":
    unittest.main()
