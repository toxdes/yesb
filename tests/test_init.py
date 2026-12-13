import contextlib
import io
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from yesb import cli, init, prompt
from yesb.config import load_config
from yesb.helpers import images

ANSWERS = {
    "description": "A tool",
    "license": "MIT",
    "maintainer": "Me <me@example.com>",
    "repository": "https://github.com/example/tool",
}


class InitTests(unittest.TestCase):
    def setUp(self):
        defaults = {name: f"example/{name}@sha256:" + "d" * 64 for name in ("deb", "rpm", "aur")}
        patcher = patch.dict(images.DEFAULT_IMAGES, defaults)
        patcher.start()
        self.addCleanup(patcher.stop)

    def project(self, files=None):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name) / "tool"
        root.mkdir()
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        for name, text in (files or {}).items():
            (root / name).write_text(text)
        return root

    def run_init(self, root, given, **options):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            init.run(root, given, **options)
        return output.getvalue()

    def test_yes_writes_a_release_toml_that_loads(self):
        root = self.project({"LICENSE": "MIT License\n\nPermission is hereby granted, free of charge, ...\n"})
        given = {**ANSWERS, "targets": list(key for key, _ in init.TARGETS), "packages_url": "https://p.example.com",
                 "tap": "example/tap", "image": "docker.io/example/tool"}
        del given["license"]
        (root / "Dockerfile.runtime").write_text("FROM scratch\n")

        output = self.run_init(root, given, yes=True)

        self.assertEqual((root / "VERSION").read_text(), "0.1.0\n")
        config = load_config(root / "release.toml")
        self.assertEqual(config.project.license, "MIT")
        package = config.packages["tool"]
        self.assertEqual((package.stage, package.description), ("tool", ANSWERS["description"]))
        self.assertEqual((package.aur.package("bin").download_from, package.homebrew.download_from), ("bucket", "bucket"))
        self.assertEqual(config.bucket.artifacts, ("tool.archive.amd64", "tool.archive.arm64", "macos", "tool.install_script"))
        self.assertTrue(config.docker and package.install_script and "apt" in config.repositories)
        self.assertIn("yesb init --yes --id tool", output)

    def test_the_printed_command_gives_the_same_files(self):
        first = self.project({"Dockerfile": "FROM debian AS build\n"})
        output = self.run_init(first, {**ANSWERS, "targets": ["apt", "github"], "packages_url": "https://p.example.com",
                                       "stage": "build", "binary": "/app/tool"}, yes=True)
        line = output.split("Same answers without prompts:\n  ")[1].strip()
        second = self.project({"Dockerfile": "FROM debian AS build\n"})

        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["-C", str(second), *shlex.split(line)[1:]]), 0)

        for name in ("release.toml", "Dockerfile", "VERSION"):
            self.assertEqual((second / name).read_text(), (first / name).read_text(), name)
        self.assertTrue((first / "Dockerfile").read_text().endswith("FROM scratch AS tool\nCOPY --from=build /app/tool /usr/bin/tool\n"))

    def test_an_existing_release_toml_needs_force_and_gives_the_defaults(self):
        old = '[project]\nid = "tool"\ndescription = "Old"\nversion_file = "VERSION"\n\n[repositories.apt]\nfrom = "bucket"\n'
        root = self.project({"release.toml": old, "VERSION": "1.2.3\n"})

        with self.assertRaisesRegex(RuntimeError, "release.toml exists: pass --force"):
            self.run_init(root, ANSWERS, yes=True)
        self.assertEqual((root / "release.toml").read_text(), old)

        prefilled = init.defaults(root)
        self.assertEqual((prefilled["description"], prefilled["targets"]), ("Old", ["apt"]))
        self.run_init(root, {**ANSWERS, "packages_url": "https://p.example.com"}, yes=True, force=True)
        self.assertIn("[repositories.apt]\n", (root / "release.toml").read_text())
        self.assertEqual((root / "VERSION").read_text(), "1.2.3\n")

    def test_invalid_answers_name_the_flag(self):
        root = self.project({"VERSION": "v1.2.3\n"})
        cases = [
            ({"targets": ["aur"]}, "--targets: AUR and Homebrew download from GitHub releases or the bucket"),
            ({"targets": ["aur", "github"], "platforms": ["amd64"]}, "--platforms: the AUR -bin package needs amd64 and arm64"),
            ({}, "--version-file: VERSION holds 'v1.2.3': remove the v"),
            ({"targets": ["apt"]}, "--packages-url: apt, rpm, apk, and bucket downloads are served from this URL"),
        ]
        for extra, message in cases:
            given = {**ANSWERS, **extra}
            if "version_file" not in extra and "VERSION holds" not in message:
                given["version_file"] = "NEW_VERSION"
            with self.subTest(message), self.assertRaisesRegex(RuntimeError, message):
                self.run_init(root, given, yes=True)
        self.assertFalse((root / "release.toml").exists())

    def test_defaults_come_from_git_and_the_license(self):
        self.assertEqual(init.https_url("git@github.com:example/tool.git"), "https://github.com/example/tool")
        self.assertEqual(init.https_url("ssh://git@codeberg.org/example/tool"), "https://codeberg.org/example/tool")
        self.assertEqual(init.https_url("https://github.com/example/tool.git"), "https://github.com/example/tool")
        self.assertEqual(init.spdx("Apache License\n Version 2.0, January 2004\n"), "Apache-2.0")
        self.assertEqual(init.spdx("GNU GENERAL PUBLIC LICENSE\n Version 3\n"), "")
        self.assertEqual(init.stages("FROM a AS build\nFROM build as test\nFROM scratch\n"), (["build", "test"], True, None))
        self.assertEqual(init.stages("FROM a AS build\nFROM scratch AS files\n"), (["build", "files"], True, "files"))


class PromptTests(unittest.TestCase):
    OPTIONS = (("a", "A"), ("b", "B"), ("c", "C"))

    def test_menu_keys_move_toggle_and_confirm(self):
        chosen, cursor = {"a"}, 0
        for key in (prompt.UP, prompt.SPACE, prompt.DOWN, prompt.SPACE):
            chosen, cursor, done = prompt.step(self.OPTIONS, chosen, cursor, key, multiple=True)
            self.assertFalse(done)
        self.assertEqual((chosen, cursor), ({"c"}, 0))
        self.assertEqual(prompt.render(self.OPTIONS, chosen, cursor, True), ["  > [ ] A", "    [ ] B", "    [x] C"])
        self.assertEqual(prompt.step(self.OPTIONS, chosen, 1, prompt.ENTER, multiple=False), ({"b"}, 1, True))
        with self.assertRaises(KeyboardInterrupt):
            prompt.step(self.OPTIONS, chosen, 0, prompt.INTERRUPT, multiple=True)

    def test_without_a_terminal_lists_are_typed(self):
        with patch("builtins.input", side_effect=["a x", "c, a", ""]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(prompt.checkboxes("Pick", self.OPTIONS, ["b"]), ["a", "c"])
            self.assertEqual(prompt.checkboxes("Pick", self.OPTIONS, ["b"]), ["b"])


if __name__ == "__main__":
    unittest.main()
