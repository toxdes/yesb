"""One release.toml with several packages: names, channels, repositories, and installers."""

import tempfile
import unittest

from support import MemoryBucket, Project

from yesb import install
from yesb.build import package_spec
from yesb.config import ConfigError
from yesb.plan import Change, Context
from yesb.publish import apt

TWO = """maintainer = "Example <example@example.com>"
license = "MIT"

[build]
platforms = ["linux/amd64", "linux/arm64"]

[packages.example]
description = "The probe"
stage = "probe"

[packages.example.deb]

[packages.example.archive]

[packages.example-hub]
description = "The hub"
stage = "hub"

[packages.example-hub.deb]
depends = ["example (= {version})"]

[packages.example-hub.archive]

[packages.example-hub.install_script]

[packages.example-hub.homebrew]
tap = "example/tap"
from = "bucket"
formula = "example-hub"
archives = { linux = "archive" }

[bucket]
url = "https://packages.example.com"
origin = "repo_origin"
label = "repo_label"
artifacts = ["archive", "example-hub.install_script"]

[github]
repository = "o/r"
tag = "v{version}"
artifacts = ["deb"]

[repositories.apt]
from = "bucket"
"""


class PackagesTests(unittest.TestCase):
    def problems(self, toml):
        with self.assertRaises(ConfigError) as caught:
            Project(self, toml).config()
        return caught.exception.problems

    def test_each_package_names_its_files_and_a_format_name_means_every_package(self):
        config = Project(self, TWO).config()

        self.assertEqual(list(config.packages), ["example", "example-hub"])
        self.assertEqual(config.artifacts["example-hub.deb.arm64"].file, "example-hub_1.2.3_arm64.deb")
        self.assertEqual(config.artifacts["example-hub.archive.amd64"].file, "example-hub_1.2.3_linux_amd64.tar.gz")
        self.assertEqual(config.artifacts["example-hub.install_script"].file, "example-hub-install.sh")
        self.assertEqual(
            config.github.artifacts,
            ("example.deb.amd64", "example.deb.arm64", "example-hub.deb.amd64", "example-hub.deb.arm64"),
        )

    def test_a_format_name_inside_a_package_means_that_package(self):
        archives = Project(self, TWO).config().packages["example-hub"].homebrew.archives
        self.assertEqual([archive.artifact.id for archive in archives], ["example-hub.archive.amd64", "example-hub.archive.arm64"])

    def test_dependencies_may_pin_the_release_version(self):
        config = Project(self, TWO, version="1.2.3-rc1").config()
        spec = package_spec(config, config.packages["example-hub"], set())
        self.assertEqual(spec["deb"]["relations"]["Depends"], ["example (= 1.2.3~rc1)"])
        self.assertEqual((spec["id"], spec["description"]), ("example-hub", "The hub"))

    def test_package_names_are_checked(self):
        problems = self.problems(
            '\n[packages.deb]\nstage = "x"\n\n[packages.Big_name]\nstage = "x"\n\n[packages.ok]\n\n[deb]\n'
        )
        self.assertEqual(problems, [
            "deb: moved to [packages.<name>.deb]; repository settings moved to [repositories.<target>]",
            "packages.deb: is a format name; pick another package name",
            "packages.Big_name: name must be lowercase letters, digits, '+' or '-'",
            "packages.ok.stage: required",
        ])

    def test_aur_package_names_differ_across_packages(self):
        aur = '\n[packages.{name}.aur.source]\nrecipe = "VERSION"\nname = "same"\n'
        toml = '\n[packages.other]\nstage = "other"\n' + aur.format(name="example") + aur.format(name="other")
        self.assertEqual(self.problems(toml), ["aur: package names must differ across packages: same, same"])

    def test_the_install_script_installs_its_package_and_reads_the_project_pointer(self):
        config = Project(self, TWO).config()
        script = install.script(config, config.packages["example-hub"])

        self.assertIn("APT_PACKAGE=example-hub\n", script)
        self.assertIn("PROJECT=example\n", script)
        self.assertIn("EXAMPLE_HUB_VERSION", script)
        self.assertEqual(install.methods(config, config.packages["example"]), ["apt"])

    def test_one_apt_publish_holds_every_package_and_marks_each(self):
        files = {f"dist/{name}_1.2.3_{arch}.deb": name for name in ("example", "example-hub") for arch in ("amd64", "arm64")}
        config = Project(self, TWO, files=files).config()
        pools = {"example": "apt/pool/main/e/example", "example-hub": "apt/pool/main/e/example-hub"}
        published = {f"{pools[name]}/{name}_1.2.3_{arch}.deb": b"" for name in pools for arch in ("amd64", "arm64")}
        markers = {f"apt/.published/{name}/1.2.3.published": b"" for name in pools}
        workdir = tempfile.TemporaryDirectory()
        self.addCleanup(workdir.cleanup)
        context = Context(config, workdir.name, allow_unsigned=True, bucket=MemoryBucket(published | markers))

        plan = apt.plan(context)

        self.assertEqual(plan.blockers, [])
        self.assertEqual({action.key for action in plan.actions}, set(published) | set(markers))
        self.assertEqual({action.change for action in plan.actions}, {Change.KEEP})


if __name__ == "__main__":
    unittest.main()
