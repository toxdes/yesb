import unittest

from support import Project

from yesb import __version__
from yesb.config import Arch, ConfigError

PACKAGES = """
description = "An example"
maintainer = "Example <example@example.com>"
license = "MIT"

[build]
platforms = ["linux/amd64", "linux/arm64"]

[deb]
depends = ["libc6"]

[rpm]
release = "2"
"""


class ConfigTests(unittest.TestCase):
    def problems(self, toml, **kwargs):
        with self.assertRaises(ConfigError) as caught:
            Project(self, toml, **kwargs).config()
        return caught.exception.problems

    def test_resolves_defaults_version_and_package_files(self):
        config = Project(self, PACKAGES).config()

        self.assertEqual(config.project.version, "1.2.3")
        self.assertEqual(config.project.name, "example")
        self.assertEqual(config.build.archs, (Arch.AMD64, Arch.ARM64))
        self.assertEqual(config.build.output_dir, config.root / "dist")
        self.assertEqual(config.deb.depends, ("libc6",))
        self.assertIsNone(config.aur)
        files = config.package_files(Arch.ARM64)
        self.assertEqual(files.deb, "example_1.2.3_arm64.deb")
        self.assertEqual(files.rpm, "example-1.2.3-2.aarch64.rpm")
        self.assertEqual(files.archive, "example_1.2.3_arm64.tar.gz")

    def test_reports_every_problem_at_once(self):
        problems = self.problems(
            '\n[hostng]\n\n[build]\nplatforms = ["linux/s390x"]\n\n[deb]\nhelper_image = "debian:latest"\n'
        )

        self.assertIn("hostng: unknown key (did you mean 'hosting'?)", problems)
        self.assertIn(
            "build.platforms: unsupported platform 'linux/s390x'; supported: linux/amd64, linux/arm64", problems
        )
        self.assertIn("deb.helper_image: must be pinned by sha256 digest", problems)
        self.assertIn("project.maintainer: required to build deb and rpm packages", problems)

    def test_rejects_unknown_nested_keys(self):
        problems = self.problems('\n[hosting.apt]\nsuit = "stable"\n')

        self.assertEqual(problems, ["hosting.apt.suit: unknown key (did you mean 'suite'?)"])

    def test_requires_matching_yesb_pin(self):
        project = Project(self, "")
        text = (project.root / "release.toml").read_text()
        (project.root / "release.toml").write_text(text.replace(f'yesb = "{__version__}"', 'yesb = "0.0.1"'))
        with self.assertRaises(ConfigError) as caught:
            project.config()
        self.assertIn("requires yesb 0.0.1", caught.exception.problems[0])
        self.assertIn("uvx yesb@0.0.1", caught.exception.problems[0])

        (project.root / "release.toml").write_text(text.replace(f'yesb = "{__version__}"\n', ""))
        with self.assertRaises(ConfigError) as caught:
            project.config()
        self.assertIn("yesb: required", caught.exception.problems)

    def test_renders_artifact_names_and_rejects_other_placeholders(self):
        config = Project(self, '\n[[release.artifacts]]\nname = "example-{version}.zip"\n').config()
        self.assertEqual(config.artifacts[0].name, "example-1.2.3.zip")

        problems = self.problems('\n[[release.artifacts]]\nname = "example-{arch}.zip"\n')
        self.assertEqual(problems, ["release.artifacts[0].name: may only contain the {version} placeholder"])

    def test_paths_stay_inside_the_project(self):
        problems = self.problems('\n[build]\noutput_dir = "../dist"\n')

        self.assertEqual(problems, ["build.output_dir: must stay inside the project root"])

    def test_aur_relationships_are_validated(self):
        aur = '\n[aur]\nsrcinfo_helper_image = "example/aur@sha256:' + "a" * 64 + '"\n'
        for setting, message in (
            ('provides = ["example>{version}"]', "aur.provides: invalid package relation: 'example>{version}'"),
            ('provides = ["example=$(uname)"]', "aur.provides: invalid package relation: 'example=$(uname)'"),
            ('conflicts = ["example-bin"]', "aur.conflicts: must not name the package itself: example-bin"),
        ):
            with self.subTest(setting=setting):
                self.assertEqual(self.problems(aur + setting + "\n"), [message])

    def test_homebrew_archives_must_name_artifacts(self):
        problems = self.problems(
            '\n[homebrew]\ntap = "example/tap"\nformula = "example"\n'
            '[[homebrew.archives]]\nartifact = "missing.zip"\narchitecture = "universal"\nurl = "https://example.com/x.zip"\n'
        )

        self.assertEqual(problems, ["homebrew.archives[0].artifact: must name a [[release.artifacts]] entry"])


if __name__ == "__main__":
    unittest.main()
