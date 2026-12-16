import unittest

from support import Project

from yesb import __version__, ci

HELPER = "x/helper@sha256:" + "a" * 64
FULL = f"""description = "An example"
maintainer = "Ex Ample <ex@example.com>"
license = "MIT"
repository = "https://github.com/o/example"

[build]
platforms = ["linux/amd64", "linux/arm64"]

[packages.example.rpm]

[github]
tag = "release-{{version}}"
artifacts = ["rpm"]

[bucket]
url = "https://packages.example.com"
origin = "example"

[repositories.rpm]
from = "bucket"

[helper_images]
rpm = "{HELPER}"
aur = "{HELPER}"

[packages.example.aur.git]
recipe = "PKGBUILD.git"
"""


def scan(host):
    return [f"{host} ssh-ed25519 KEY"]


class CiTests(unittest.TestCase):
    def test_a_full_release_signs_pins_ssh_hosts_and_publishes_everything(self):
        project = Project(self, FULL, files={"PKGBUILD.git": ""})

        path, secrets, known_hosts = ci.init(project.config(), scan=scan)
        text = path.read_text()

        self.assertEqual(path, project.root / ".github/workflows/release.yml")
        self.assertEqual(
            secrets,
            [*ci.STORAGE, "GPG_PRIVATE_KEY", "GPG_KEY_ID", "GPG_PASSPHRASE", "SSH_PRIVATE_KEY"],
        )
        self.assertEqual(known_hosts, ["aur.archlinux.org ssh-ed25519 KEY"])
        self.assertIn('tags: ["release-*"]', text)
        self.assertIn("contents: write", text)
        self.assertIn("docker/setup-qemu-action@", text)
        self.assertIn("          aur.archlinux.org ssh-ed25519 KEY\n", text)
        self.assertIn("git config --global user.email ex@example.com", text)
        self.assertIn(f"uvx yesb@{__version__} lint", text)
        build = text[text.index(f"yesb@{__version__} build") :]
        self.assertIn("GPG_KEY_ID: ${{ secrets.GPG_KEY_ID }}", build[: build.index("- run:")])
        lint = text[text.index(f"yesb@{__version__} lint") :]
        self.assertIn("GPG_KEY_ID: ${{ secrets.GPG_KEY_ID }}", lint[: lint.index("- run:")])
        self.assertIn("GH_TOKEN: ${{ github.token }}", text[text.index("publish --all") :])
        self.assertIn("AWS_REGION: ${{ secrets.AWS_REGION }}", text[text.index("publish --all") :])

    def test_bucket_downloads_need_only_storage(self):
        toml = '\n[artifacts.zip]\nfile = "x.zip"\n\n[bucket]\nurl = "https://x.example.com"\nartifacts = ["zip"]\n'

        text = ci.workflow(Project(self, toml).config(), [])

        self.assertIn("persist-credentials: false", text)
        self.assertNotIn("qemu", text)
        self.assertNotIn("gpg", text)
        self.assertNotIn("push:", text)
        self.assertIn("contents: read", text)
        self.assertNotIn(" lint", text)
        self.assertEqual(ci.secrets(Project(self, toml).config()), list(ci.STORAGE))

    def test_keeps_an_existing_workflow_unless_forced(self):
        project = Project(self, FULL, files={".github/workflows/release.yml": "mine", "PKGBUILD.git": ""})

        with self.assertRaisesRegex(RuntimeError, "exists; pass --force"):
            ci.init(project.config(), scan=scan)
        self.assertEqual((project.root / ".github/workflows/release.yml").read_text(), "mine")
        ci.init(project.config(), force=True, scan=scan)
        self.assertIn("name: Release", (project.root / ".github/workflows/release.yml").read_text())


if __name__ == "__main__":
    unittest.main()
