import unittest
from unittest.mock import patch

from support import Project

from yesb import __version__
from yesb.config import Arch, ConfigError
from yesb.config.model import pacman_version, package_version, release_version
from yesb.helpers import images
from yesb.publish import TARGETS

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

[archive]
"""
AUR_IMAGE = '\n[helper_images]\naur = "example/aur@sha256:' + "a" * 64 + '"\n'
BUCKET = '\n[bucket]\nurl = "https://packages.example.com"\norigin = "repo_origin"\n'
ARCHIVE = '\n[build]\nplatforms = ["linux/amd64"]\n\n[archive]\n'


class ConfigTests(unittest.TestCase):
    def problems(self, toml, **kwargs):
        with self.assertRaises(ConfigError) as caught:
            Project(self, toml, **kwargs).config()
        return caught.exception.problems

    def test_a_pre_release_keeps_its_name_in_files_and_sorts_first_in_packages(self):
        config = Project(self, PACKAGES, version="2.3.4-rc1").config()
        files = {artifact_id: artifact.file for artifact_id, artifact in config.artifacts.items()}

        self.assertEqual(files["deb.arm64"], "example_2.3.4-rc1_arm64.deb")
        self.assertEqual(files["rpm.arm64"], "example-2.3.4.rc1-2.aarch64.rpm")
        self.assertEqual(files["archive.arm64"], "example_2.3.4-rc1_linux_arm64.tar.gz")
        self.assertEqual(package_version("2.3.4-rc1"), "2.3.4~rc1")
        self.assertEqual(pacman_version("2.3.4-beta.2"), "2.3.4beta.2")
        self.assertEqual(release_version("2.3.4~rc1"), "2.3.4-rc1")

    def test_versions_start_with_a_digit_and_have_one_lettered_pre_release(self):
        for version, problem in {
            "v2.3.4": "'v2.3.4': remove the v; [github].tag adds it",
            "2.3.4-1": "'2.3.4-1': use digits, letters, '.', '+', and one pre-release suffix such as -rc1",
            "2.3.4-rc-1": "'2.3.4-rc-1': use digits, letters, '.', '+', and one pre-release suffix such as -rc1",
            "2.3.4~rc1": "'2.3.4~rc1': use digits, letters, '.', '+', and one pre-release suffix such as -rc1",
        }.items():
            self.assertEqual(self.problems("", version=version), [f"project.version_file: {problem}"])
        for version in ("2025.12.12.1", "2.3.4-rc1", "1.0.0-beta.2", "1.0+git5"):
            self.assertEqual(Project(self, "", version=version).config().project.version, version)

    def test_resolves_defaults_version_and_package_files(self):
        config = Project(self, PACKAGES).config()

        self.assertEqual(config.project.version, "1.2.3")
        self.assertEqual(config.project.name, "example")
        self.assertEqual(config.build.archs, (Arch.AMD64, Arch.ARM64))
        self.assertEqual(config.build.output_dir, config.root / "dist")
        self.assertEqual(config.deb.relations, {"Depends": ("libc6",)})
        self.assertIsNone(config.aur)
        files = {artifact_id: artifact.file for artifact_id, artifact in config.artifacts.items()}
        self.assertEqual(files["deb.arm64"], "example_1.2.3_arm64.deb")
        self.assertEqual(files["rpm.arm64"], "example-1.2.3-2.aarch64.rpm")
        self.assertEqual(files["archive.arm64"], "example_1.2.3_linux_arm64.tar.gz")
        self.assertEqual(config.artifacts["deb.amd64"].arch, Arch.AMD64)

    def test_reports_every_problem_at_once(self):
        problems = self.problems(
            '\n[bukcet]\n\n[build]\nplatforms = ["linux/s390x"]\n\n[deb]\n\n[helper_images]\napt = "debian:latest"\n'
        )

        self.assertIn("bukcet: unknown key (did you mean 'bucket'?)", problems)
        self.assertIn(
            "build.platforms: unsupported platform 'linux/s390x'; supported: linux/amd64, linux/arm64", problems
        )
        self.assertIn("helper_images.apt: must be pinned by sha256 digest", problems)
        self.assertIn("project.maintainer: required to build deb, rpm, and apk packages", problems)

    def test_the_dockerfile_installs_files_and_appimage_paths_point_into_it(self):
        problems = self.problems(
            PACKAGES
            + """
[package]
binary = "example"

[[package.assets]]
source = "LICENSE"
dest = "/usr/share/licenses/example/LICENSE"

[package.lint]

[appimage]
icon = "example.png"
"""
        )
        removed = "removed: install files in the Dockerfile's last stage, at their installed paths"
        self.assertEqual(
            problems,
            [
                f"package.binary: {removed}",
                f"package.assets: {removed}",
                "package.lint: moved to [lint]",
                "appimage.icon: must be an absolute package path",
            ],
        )
        self.assertIsNone(Project(self, PACKAGES).config().package.appimage)
        appimage = Project(self, PACKAGES + "\n[appimage]\n").config().package.appimage
        self.assertEqual((str(appimage.binary), appimage.icon), ("/usr/bin/example", None))

    def test_deb_and_rpm_need_a_helper_image_when_yesb_names_none(self):
        with patch.dict(images.DEFAULT_IMAGES, deb=None, rpm=None):
            problems = self.problems(PACKAGES)
        self.assertEqual(problems, [
            "helper_images.apt: required; this yesb version names no default image",
            "helper_images.rpm: required; this yesb version names no default image",
        ])
        problems = self.problems(PACKAGES.replace("[deb]\n", '[deb]\nhelper_image = "x"\n'))
        self.assertEqual(problems, ["deb.helper_image: moved to [helper_images] apt = ..."])

    def test_package_model_is_validated(self):
        problems = self.problems(
            PACKAGES.replace('depends = ["libc6"]', 'depends = ["libc6\\nEvil: yes"]\nrecommends = ["x (>= 1)"]')
            + """
[deb.scripts]
postinst = "missing.sh"
"""
        )

        self.assertIn("deb.depends: invalid package relation: 'libc6\\nEvil: yes'", problems)
        self.assertTrue(any(problem.startswith("deb.scripts.postinst: not a file:") for problem in problems))
        self.assertFalse(any(problem.startswith("deb.recommends") for problem in problems))

    def test_lint_overrides_need_a_known_tool_and_a_reason(self):
        problems = self.problems(
            PACKAGES
            + """
[[lint.overrides]]
tool = "lintian"
tag = "no-copyright-file"

[[lint.overrides]]
tool = "pylint"
tag = "x"
reason = "y"
"""
        )

        self.assertIn("lint.overrides[0].reason: required", problems)
        self.assertIn("lint.overrides[1].tool: must be one of: lintian, rpmlint, namcap", problems)

    def test_long_description_rejects_tabs(self):
        problems = self.problems(PACKAGES.replace('license = "MIT"', 'license = "MIT"\nlong_description = "a\\tb"'))

        self.assertEqual(problems, ["project.long_description: must not contain tabs or control characters"])

    def test_repository_sections_select_publish_targets(self):
        config = Project(self, PACKAGES).config()
        self.assertEqual([target.name for target in TARGETS if target.configured(config)], [])

        repositories = BUCKET + '\n[deb.repository]\nfrom = "bucket"\n\n[rpm.repository]\nfrom = "bucket"\n'
        config = Project(self, PACKAGES + repositories).config()
        self.assertEqual([target.name for target in TARGETS if target.configured(config)], ["apt", "rpm"])
        self.assertEqual((config.deb.repository.prefix, config.rpm.repository.prefix), ("apt", "rpm"))

        self.assertEqual(
            self.problems(PACKAGES + '\n[deb.repository]\nfrom = "github"\n'),
            ["deb.repository.from: must be bucket"],
        )
        self.assertEqual(self.problems(PACKAGES + '\n[deb.repository]\n'), ["deb.repository.from: required"])

    def test_removed_sections_name_their_replacements(self):
        problems = self.problems(
            '\n[hosting]\npublic_base_url = "https://x"\n\n[direct]\nartifacts = []\n'
            '\n[downloads]\nfrom = "direct"\n\n[install]\n'
        )
        self.assertEqual(problems, [
            "hosting: replaced by [bucket] url, origin, label, prefix and [deb.repository], [rpm.repository], "
            "[apk.repository]",
            "direct: moved to [bucket] artifacts",
            "downloads: removed; set from in [aur.bin], [homebrew], and [install_script]",
            "install: replaced by [install_script]",
        ])

    def test_rejects_unknown_nested_keys(self):
        problems = self.problems(PACKAGES + BUCKET + '\n[deb.repository]\nfrom = "bucket"\nsuit = "stable"\n')

        self.assertEqual(problems, ["deb.repository.suit: unknown key (did you mean 'suite'?)"])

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

    def test_renders_artifact_files_and_rejects_other_placeholders(self):
        config = Project(self, '\n[artifacts.windows]\nfile = "example-{version}.zip"\n').config()
        self.assertEqual(config.artifacts["windows"].file, "example-1.2.3.zip")

        problems = self.problems('\n[artifacts.windows]\nfile = "example-{arch}.zip"\n')
        self.assertEqual(problems, ["artifacts.windows.file: may only contain the {version} placeholder"])

    def test_explains_removed_and_reserved_artifact_forms(self):
        self.assertEqual(
            self.problems('\n[[release.artifacts]]\nname = "x.zip"\n'),
            ["release.artifacts: replaced by [artifacts.<name>] and [bucket] or [github] artifacts"],
        )
        self.assertEqual(
            self.problems('\n[artifacts]\ndeb = ["*.deb"]\n'),
            ["artifacts.deb: must be a table with file = ...; pattern lists are removed"],
        )
        self.assertEqual(
            self.problems('\n[artifacts."tar.amd64"]\nfile = "x.tar.gz"\n'),
            ["artifacts.tar.amd64: names starting with deb, rpm, apk, archive, appimage, install_script, tar "
             "are reserved"],
        )

    def test_artifact_lists_use_names_defined_in_the_file(self):
        toml = PACKAGES + BUCKET + 'artifacts = ["archive", "deb.arm64", "windows"]\n'
        toml += '\n[artifacts.windows]\nfile = "example.exe"\n'
        bucket = Project(self, toml).config().bucket
        self.assertEqual(bucket.artifacts, ("archive.amd64", "archive.arm64", "deb.arm64", "windows"))

        problems = self.problems(PACKAGES + BUCKET + 'artifacts = ["tar.arm64", "appimage"]\n')
        self.assertEqual(problems, [
            "bucket.artifacts: 'tar.arm64' is not defined (did you mean 'rpm.arm64'?); defined: archive, deb, rpm",
            "bucket.artifacts: 'appimage' is not defined; defined: archive, deb, rpm",
        ])

    def test_channels_download_only_published_files(self):
        aur = AUR_IMAGE + '\n[aur.bin]\nfrom = "bucket"\n'
        both = '\n[build]\nplatforms = ["linux/amd64", "linux/arm64"]\n\n[archive]\n'
        self.assertEqual(
            self.problems(AUR_IMAGE + both + "\n[aur.bin]\n"), ["aur.bin.from: required"]
        )
        self.assertEqual(
            self.problems(aur + both), ["aur.bin.from: bucket requires a [bucket] section"]
        )
        problems = self.problems(aur + both + BUCKET + 'artifacts = ["archive.amd64"]\n')
        self.assertEqual(problems, ["aur.bin.from: [bucket] artifacts must include archive"])

    def test_install_script_is_an_artifact_that_downloads_the_archive(self):
        toml = ARCHIVE + BUCKET + 'artifacts = ["archive", "install_script"]\n\n[install_script]\nfrom = "bucket"\n'
        config = Project(self, toml).config()
        self.assertEqual(config.artifacts["install_script"].file, "example-install.sh")
        self.assertEqual(config.install_script.download_from, "bucket")
        self.assertEqual(
            self.problems('\n[install_script]\nfrom = "bucket"\n'),
            ["install_script.from: downloads the archive; add [archive]"],
        )

    def test_github_release_defaults_repository_from_project(self):
        toml = (
            'repository = "https://github.com/Owner/my.app.git"\n'
            + ARCHIVE + '\n[github]\ntag = "v{version}"\nartifacts = ["archive"]\n'
        )
        github = Project(self, toml).config().github
        self.assertEqual(
            (github.repository, github.tag, github.artifacts), ("Owner/my.app", "v1.2.3", ("archive.amd64",))
        )

    def test_choices_that_ship_a_release_have_no_default(self):
        toml = (
            '\n[deb]\n' + BUCKET.replace('origin = "repo_origin"\n', "")
            + '\n[deb.repository]\nfrom = "bucket"\n\n[github]\nrepository = "o/r"\nartifacts = ["deb"]\n'
        )
        self.assertEqual(
            self.problems(PACKAGES.split("[build]")[0] + toml),
            ["build.platforms: required", "bucket.origin: required", "github.tag: required"],
        )
        config = Project(self, BUCKET.replace('origin = "repo_origin"\n', "")).config()
        self.assertEqual((config.build.archs, config.origin), ((Arch.AMD64,), "example"))

    def test_github_release_needs_repository_and_known_names(self):
        problems = self.problems('repository = "https://git.example.com/x"\n\n[github]\nartifacts = ["windows"]\n')
        self.assertEqual(
            problems,
            [
                "github.repository: required",
                "github.tag: required",
                "github.artifacts: 'windows' is not defined; defined: (none)",
            ],
        )
        self.assertEqual(
            self.problems(
                ARCHIVE + '\n[github]\nrepository = "o/r"\ntag = "v{version}..x"\nartifacts = ["archive"]\n'
            ),
            ["github.tag: not a valid tag: 'v1.2.3..x'"],
        )

    def test_channels_download_from_the_github_release(self):
        toml = (
            ARCHIVE + '\n[github]\nrepository = "o/r"\ntag = "release-{version}"\nartifacts = ["archive"]\n'
            '\n[install_script]\nfrom = "github"\n'
        )
        config = Project(self, toml).config()
        self.assertEqual(
            config.download_url("github", config.artifacts["archive.amd64"]),
            "https://github.com/o/r/releases/download/release-1.2.3/example_1.2.3_linux_amd64.tar.gz",
        )

    def test_github_history_needs_the_packages_on_github(self):
        repository = BUCKET + '\n[rpm.repository]\nfrom = "bucket"\nhistory = "github"\n'
        toml = PACKAGES + '\n[github]\nrepository = "o/r"\ntag = "v{version}"\nartifacts = ["rpm.amd64"]\n' + repository
        self.assertEqual(self.problems(toml), ["rpm.repository.history: [github] artifacts must include rpm"])
        for history, message in (("all", "must be one of: bucket, github"), ("direct", "renamed to bucket")):
            toml = PACKAGES + BUCKET + f'\n[rpm.repository]\nfrom = "bucket"\nhistory = "{history}"\n'
            self.assertEqual(self.problems(toml), [f"rpm.repository.history: {message}"])

    def test_builds_every_declared_format(self):
        config = Project(self, PACKAGES).config()
        self.assertEqual(
            sorted(artifact.id for artifact in config.built()),
            ["archive.amd64", "archive.arm64", "deb.amd64", "deb.arm64", "rpm.amd64", "rpm.arm64"],
        )
        self.assertEqual(Project(self, "").config().built(), [])

    def test_paths_stay_inside_the_project(self):
        problems = self.problems('\n[build]\noutput_dir = "../dist"\n')

        self.assertEqual(problems, ["build.output_dir: must stay inside the project root"])

    def test_aur_relationships_are_validated(self):
        aur = AUR_IMAGE + '\n[aur.git]\nrecipe = "VERSION"\n'
        for setting, message in (
            ('provides = ["example>{version}"]', "aur.git.provides: invalid package relation: 'example>{version}'"),
            ('provides = ["example=$(uname)"]', "aur.git.provides: invalid package relation: 'example=$(uname)'"),
            ('conflicts = ["example-git"]', "aur.git.conflicts: must not name the package itself: example-git"),
        ):
            with self.subTest(setting=setting):
                self.assertEqual(self.problems(aur + setting + "\n"), [message])

    def test_old_aur_keys_name_their_tables(self):
        aur = AUR_IMAGE + '\n[aur]\nsrcinfo_helper_image = "x"\n'
        problems = self.problems(aur + 'binary = true\ngit = "VERSION"\nbinary_package = "x"\n')
        self.assertEqual(problems, [
            "aur.binary_package: moved to [aur.bin] name",
            "aur.binary: moved to [aur.bin], an empty table",
            "aur.git: moved to [aur.git] recipe",
            "aur.srcinfo_helper_image: moved to [helper_images] aur = ...",
        ])

    def test_docker_builds_the_build_platforms_unless_set(self):
        toml = '\n[build]\nplatforms = ["linux/amd64", "linux/arm64"]\n\n[docker]\nimage = "docker.io/o/example"\ndockerfile = "VERSION"\n'
        archs = Project(self, toml).config().docker.archs
        self.assertEqual([arch.platform for arch in archs], ["linux/amd64", "linux/arm64"])

    def test_homebrew_archives_must_name_artifacts(self):
        problems = self.problems(
            '\n[homebrew]\ntap = "example/tap"\nformula = "example"\narchives = { macos = "missing" }\n'
        )

        self.assertEqual(problems, [
            "homebrew.archives.macos: 'missing' is not defined; defined: (none)",
            "homebrew.from: required",
        ])

    def test_homebrew_linux_takes_one_archive_per_platform(self):
        toml = (
            '\n[build]\nplatforms = ["linux/amd64", "linux/arm64"]\n\n[archive]\n' + BUCKET
            + 'artifacts = ["archive"]\n\n[homebrew]\ntap = "example/tap"\nfrom = "bucket"\nformula = "example"\n'
            + 'archives = { linux = "archive" }\n'
        )
        archives = Project(self, toml).config().homebrew.archives
        self.assertEqual(
            [(archive.artifact.id, archive.os, archive.cpu) for archive in archives],
            [("archive.amd64", "linux", "intel"), ("archive.arm64", "linux", "arm")],
        )


if __name__ == "__main__":
    unittest.main()
