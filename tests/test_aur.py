import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from support import Project

from yesb.config import ConfigError
from yesb.config.model import Aur, AurPackage
from yesb.helpers import container
from yesb.publish import aur
from yesb.plan import Change, Context
from yesb.publish.aur import binary_recipe, generate_srcinfo, package_update, recipe, validate_relationships

HELPER = "example/aur-helper@sha256:" + "a" * 64
AUR = f'\nmaintainer = "Maintainer <maintainer@example.com>"\n\n[helper_images]\naur = "{HELPER}"\n\n[packages.example.aur]\n'
REQUIRED = {"provides": ["example=1.2.3"], "conflicts": ["example"]}


def sourced(pkgbuild, *arrays):
    """Evaluate PKGBUILD arrays the way makepkg does."""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "PKGBUILD"
        path.write_text(pkgbuild)
        expansion = " ".join(f'"${{{name}[@]}}"' for name in arrays)
        result = subprocess.run(
            ["bash", "-c", f'source "$1"; printf "%s\\n" {expansion}', "bash", str(path)],
            check=True,
            capture_output=True,
            text=True,
        )
    return result.stdout.splitlines()


def package(name, provides=None, conflicts=None):
    return AurPackage("bin", name, None, (), provides, conflicts)


def rendered(project, kind):
    config = project.config()
    return recipe(config, config.packages["example"].aur.package(kind))


class AurRelationshipTests(unittest.TestCase):
    def test_alternatives_provide_and_conflict_with_the_canonical_package(self):
        aur = Aur(None, "example", ())
        self.assertEqual(aur.relationships("1.2.3", package("example-bin")), REQUIRED)
        self.assertEqual(aur.relationships("1.2.3", package("example-git")), REQUIRED)
        self.assertEqual(aur.relationships("1.2.3", package("example")), {"provides": [], "conflicts": []})
        self.assertEqual(
            Aur(None, "other", ()).relationships("1.2.3", package("example-bin")),
            {"provides": ["other=1.2.3"], "conflicts": ["other"]},
        )

    def test_overrides_replace_defaults_for_that_package_only(self):
        aur = Aur(None, "example", ())
        custom = package("example-bin", ("custom={version}", "interface"), ("custom<2.0",))
        self.assertEqual(
            aur.relationships("1.2.3", custom),
            {"provides": ["custom=1.2.3", "interface"], "conflicts": ["custom<2.0"]},
        )
        self.assertEqual(aur.relationships("1.2.3", package("example-bin", (), ())), {"provides": [], "conflicts": []})

    def test_each_package_has_its_own_table(self):
        files = {"PKGBUILD": "", "PKGBUILD.git": ""}
        toml = AUR + '\n[packages.example.aur.source]\nrecipe = "PKGBUILD"\nname = "other"\n\n[packages.example.aur.git]\nrecipe = "PKGBUILD.git"\n'
        aur = Project(self, toml, files=files).config().packages["example"].aur
        self.assertEqual([(p.kind, p.name) for p in aur.packages], [("source", "other"), ("git", "other-git")])
        self.assertEqual(aur.canonical, "other")


class AurRecipeTests(unittest.TestCase):
    def test_binary_recipe_expands_version_and_relationships(self):
        config = Project(
            self,
            AUR
            + '\n[packages.example.aur.bin]\nfrom = "bucket"\n\n[build]\nplatforms = ["linux/amd64", "linux/arm64"]\n\n[packages.example.archive]\n'
            + '\n[bucket]\nurl = "https://packages.example.com"\nartifacts = ["archive"]\n',
            files={"dist/example_1.2.3_linux_amd64.tar.gz": "amd64", "dist/example_1.2.3_linux_arm64.tar.gz": "arm64"},
        ).config()

        owner = config.packages["example"]
        pkgbuild = binary_recipe(config, owner, aur.release_archives(config, owner))

        self.assertEqual(sourced(pkgbuild, "provides", "conflicts"), ["example=1.2.3", "example"])
        self.assertIn("::https://packages.example.com/releases/example_1.2.3_linux_amd64.tar.gz", pkgbuild)
        self.assertIn("::https://packages.example.com/releases/example_1.2.3_linux_arm64.tar.gz", pkgbuild)
        if shutil.which("makepkg"):
            with tempfile.TemporaryDirectory() as directory:
                (Path(directory) / "PKGBUILD").write_text(pkgbuild)
                result = subprocess.run(
                    ["makepkg", "--printsrcinfo"], cwd=directory, check=True, capture_output=True, text=True
                )
            validate_relationships(result.stdout, "example-bin", REQUIRED)

    def test_binary_recipe_lists_only_the_built_architectures(self):
        config = Project(
            self,
            AUR
            + '\n[packages.example.aur.bin]\nfrom = "bucket"\n\n[build]\nplatforms = ["linux/amd64"]\n\n[packages.example.archive]\n'
            + '\n[bucket]\nurl = "https://packages.example.com"\nartifacts = ["archive"]\n',
            files={"dist/example_1.2.3_linux_amd64.tar.gz": "amd64"},
        ).config()

        owner = config.packages["example"]
        pkgbuild = binary_recipe(config, owner, aur.release_archives(config, owner))

        self.assertIn("arch=('x86_64')\n", pkgbuild)
        self.assertIn("source_x86_64=", pkgbuild)
        self.assertNotIn("aarch64", pkgbuild)

    def test_git_recipe_gets_static_pkgver_and_template_is_untouched(self):
        original = 'pkgname=example-git\npkgver=0.1\nprovides=("example=${pkgver}")\nconflicts=(example)\n'
        project = Project(self, AUR + '\n[packages.example.aur.git]\nrecipe = "PKGBUILD"\n', files={"PKGBUILD": original})

        pkgbuild = rendered(project, "git")

        self.assertIn("pkgver=1.2.3", pkgbuild)
        self.assertEqual((project.root / "PKGBUILD").read_text(), original)

    def test_stable_source_recipe_pins_the_release_tag(self):
        original = 'pkgname=example\npkgver=0.1\nsource=("git+https://example.com/example.git#tag=v${pkgver}")\n'
        project = Project(self, AUR + '\n[packages.example.aur.source]\nrecipe = "PKGBUILD.source"\n', files={"PKGBUILD.source": original})

        self.assertEqual(
            sourced(rendered(project, "source"), "source"), ["git+https://example.com/example.git#tag=v1.2.3"]
        )

    def test_a_pre_release_sets_pkgver_and_keeps_the_tag_in_version(self):
        original = (
            'pkgname=example\npkgver=0.1\n_version=0.1\n'
            'source=("git+https://example.com/example.git#tag=v${_version}")\n'
        )
        project = Project(
            self, AUR + '\n[packages.example.aur.source]\nrecipe = "PKGBUILD.source"\n', version="2.0.0-rc1", files={"PKGBUILD.source": original}
        )

        pkgbuild = rendered(project, "source")

        self.assertIn("pkgver=2.0.0rc1\n", pkgbuild)
        self.assertEqual(sourced(pkgbuild, "source"), ["git+https://example.com/example.git#tag=v2.0.0-rc1"])

    def test_stable_source_rejects_a_moving_version_function(self):
        project = Project(
            self,
            AUR + '\n[packages.example.aur.source]\nrecipe = "PKGBUILD.source"\n',
            files={"PKGBUILD.source": "pkgver=1.2.3\npkgver() { echo moving; }\n"},
        )
        with self.assertRaisesRegex(RuntimeError, "must not define pkgver"):
            rendered(project, "source")

    def test_missing_template_is_a_config_error(self):
        with self.assertRaises(ConfigError) as caught:
            Project(self, AUR + '\n[packages.example.aur.source]\nrecipe = "missing"\n').config()
        self.assertIn("aur.source.recipe: not a file", caught.exception.problems[0])

    def test_maintainer_defaults_to_the_project(self):
        toml = AUR + '\n[packages.example.aur.git]\nrecipe = "PKGBUILD.git"\n'
        config = Project(self, toml, files={"PKGBUILD.git": ""}).config()
        self.assertEqual(config.packages["example"].aur.maintainer, "Maintainer <maintainer@example.com>")


class NoBucket:
    def __getattr__(self, name):
        raise AssertionError(f"bucket used: {name}")


class AurPlanTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workdir = Path(directory.name)
        self.project = Project(
            self,
            AUR + '\n[packages.example.aur.git]\nrecipe = "PKGBUILD.git"\n',
            files={"PKGBUILD.git": "pkgname=example-git\npkgver=0.1\n"},
        )

    def context(self):
        return Context(self.project.config(), self.workdir, bucket=NoBucket())

    def update(self, published, srcinfo):
        """Plan an update against an AUR checkout holding the published files."""

        def clone(command, **_):
            checkout = Path(command[-1])
            checkout.mkdir()
            for name, content in published.items():
                (checkout / name).write_text(content)

        with patch.object(aur, "run", side_effect=clone), patch.object(aur, "generate_srcinfo", return_value=srcinfo):
            context = self.context()
            owner = context.config.packages["example"].aur
            return package_update(context, owner, owner.package("git"), "pkgver=1.2.3\n")

    def test_plans_only_configured_packages_without_storage(self):
        with patch.object(aur, "check_tools"), patch.object(aur, "package_update") as update:
            plan = aur.plan(self.context())

        self.assertEqual([call.args[2].name for call in update.call_args_list], ["example-git"])
        self.assertEqual(len(plan.actions), 1)

    def test_compares_with_the_published_recipe(self):
        srcinfo = "pkgbase = example-git\n\tpkgver = 1.2.3\n\tprovides = example=1.2.3\n\tconflicts = example\npkgname = example-git\n"
        new = self.update({}, srcinfo)
        self.assertEqual((new.change, new.label), (Change.ADD, "example-git 1.2.3"))

        old = srcinfo.replace("1.2.3", "1.2.2")
        shutil.rmtree(self.workdir / "example-git")
        shutil.rmtree(self.workdir / "example-git.staged")
        changed = self.update({"PKGBUILD": "pkgver=1.2.2\n", ".SRCINFO": old}, srcinfo)
        self.assertEqual((changed.change, changed.label), (Change.CHANGE, "example-git 1.2.2 -> 1.2.3"))
        self.assertEqual(changed.files, {"PKGBUILD": "pkgver=1.2.3\n", ".SRCINFO": srcinfo})

        shutil.rmtree(self.workdir / "example-git")
        shutil.rmtree(self.workdir / "example-git.staged")
        same = self.update({"PKGBUILD": "pkgver=1.2.3\n", ".SRCINFO": srcinfo}, srcinfo)
        self.assertEqual(same.change, Change.KEEP)

    def test_missing_relationships_stop_planning(self):
        srcinfo = "pkgbase = example-git\npkgver = 1.2.3\npkgname = example-git\n"
        with self.assertRaisesRegex(RuntimeError, "missing provides"):
            self.update({}, srcinfo)

    def test_srcinfo_relationships_include_package_overrides(self):
        base = "pkgbase = example-git\nprovides = example=1.2.3\nconflicts = example\n"
        validate_relationships(base + "pkgname = example-git\n", "example-git", REQUIRED)
        for fields in (
            "provides = example\n",
            "provides = example=0.1\n",
            "conflicts =\n",
            "provides = example=1.2.3\nconflicts = example-git\n",
        ):
            with self.subTest(fields=fields), self.assertRaises(RuntimeError):
                validate_relationships(base + "pkgname = example-git\n" + fields, "example-git", REQUIRED)
        with self.assertRaises(RuntimeError):
            validate_relationships(base + "pkgname = other\n", "example-git", REQUIRED)


class SrcinfoHelperTests(unittest.TestCase):
    def test_helper_runs_isolated(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="pkgbase = example\n", stderr="")
            with patch.object(container.subprocess, "run", return_value=completed) as run:
                srcinfo = generate_srcinfo(repo, HELPER)

        self.assertEqual(srcinfo, "pkgbase = example\n")
        command = run.call_args.args[0]
        for flag in ("--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges"):
            self.assertIn(flag, command)
        self.assertIn(f"type=bind,src={repo},dst=/input,readonly", command)
        self.assertEqual(command[command.index("--entrypoint") + 1], "sh")
        self.assertEqual(command[-2:], ["-c", "cp -- /input/PKGBUILD /work/PKGBUILD && makepkg --printsrcinfo"])

    def test_helper_image_must_be_digest_pinned(self):
        with self.assertRaises(ConfigError) as caught:
            Project(self, '\n[helper_images]\naur = "archlinux:latest"\n\n[packages.example.aur.git]\nrecipe = "VERSION"\n').config()
        self.assertEqual(caught.exception.problems, ["helper_images.aur: must be pinned by sha256 digest"])


if __name__ == "__main__":
    unittest.main()
