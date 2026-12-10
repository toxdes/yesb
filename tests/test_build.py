import io
import json
import os
import tarfile
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch

from support import Project

from yesb import package
from yesb.build import installed_paths, package_spec, platform_tree
from yesb.config import Arch

PACKAGES = """
description = "An example"
maintainer = "Example <example@example.com>"
license = "MIT"

[build]
platforms = ["linux/arm64"]

[packages.example.deb]
[packages.example.rpm]
[packages.example.archive]
"""

SYSTEMD_FILES = {PurePosixPath("/usr/lib/sysusers.d/example.conf"), PurePosixPath("/usr/lib/tmpfiles.d/example.conf")}


class PackageSpecTests(unittest.TestCase):
    def test_spec_carries_resolved_names(self):
        spec = package_spec(config := Project(self, PACKAGES).config(), config.packages["example"], set())

        self.assertEqual(spec["version"], "1.2.3")
        self.assertEqual(
            spec["archs"]["arm64"]["files"],
            {
                "deb": "example_1.2.3_arm64.deb",
                "rpm": "example-1.2.3-1.aarch64.rpm",
                "tar": "example_1.2.3_linux_arm64.tar.gz",
            },
        )
        self.assertEqual(spec["deb"]["scripts"], {})
        json.dumps(spec)

    def systemd_spec(self, postinst=None):
        config = PACKAGES.replace(
            "[packages.example.deb]",
            '[packages.example.deb]\ndepends = ["libc6"]\n' + ('[packages.example.deb.scripts]\npostinst = "packaging/postinst"\n' if postinst else ""),
        )
        files = {"packaging/postinst": postinst} if postinst else {}
        return package_spec(config := Project(self, config, files=files).config(), config.packages["example"], SYSTEMD_FILES)

    def test_deb_applies_shipped_sysusers_and_tmpfiles(self):
        deb = self.systemd_spec()["deb"]

        self.assertEqual(
            deb["relations"]["Depends"],
            ["libc6", "systemd | systemd-standalone-sysusers | systemd-sysusers", "systemd | systemd-standalone-tmpfiles"],
        )
        postinst = deb["scripts"]["postinst"]
        self.assertTrue(postinst.startswith("#!/bin/sh\n"))
        self.assertIn('\n    systemd-sysusers ${DPKG_ROOT:+--root="$DPKG_ROOT"}\n', postinst)
        self.assertIn('systemd-tmpfiles ${DPKG_ROOT:+--root="$DPKG_ROOT"} --create example.conf\n', postinst)
        self.assertLess(postinst.index("systemd-sysusers"), postinst.index("systemd-tmpfiles"))

    def test_project_postinst_runs_after_the_systemd_hook(self):
        postinst = self.systemd_spec("#!/bin/sh -e\necho project\n")["deb"]["scripts"]["postinst"]

        self.assertTrue(postinst.startswith("#!/bin/sh -e\ncase "))
        self.assertTrue(postinst.endswith("esac\necho project\n"))

    def test_project_postinst_must_be_sh_to_take_the_hook(self):
        with self.assertRaisesRegex(RuntimeError, "deb.scripts.postinst: must start with #!/bin/sh"):
            self.systemd_spec("#!/bin/bash\necho project\n")

    def test_rpm_post_applies_sysusers_and_tmpfiles_before_project_post(self):
        config = PACKAGES.replace("[packages.example.rpm]", '[packages.example.rpm.scripts]\npost = "post.sh"\n')
        rpm = package_spec(config := Project(self, config, files={"post.sh": "echo project\n"}).config(), config.packages["example"], SYSTEMD_FILES)["rpm"]

        self.assertEqual(
            rpm["scriptlets"],
            "%post -p /bin/sh\nsystemd-sysusers\nsystemd-tmpfiles --create example.conf\necho project\n",
        )
        self.assertEqual(rpm["relations"]["Requires(post)"], ["/usr/bin/systemd-sysusers", "/usr/bin/systemd-tmpfiles"])

    def test_package_metadata_is_generated_from_the_project(self):
        config = PACKAGES.replace(
            'license = "MIT"',
            'license = "MIT"\nlicense_file = "LICENSE"\nhomepage = "https://example.com"\n'
            'long_description = """\nFirst paragraph.\n\nSecond paragraph."""',
        )
        files = {"LICENSE": "Copyright (c) Example\n\nPermission is granted.\n"}
        with patch.dict(os.environ, {"SOURCE_DATE_EPOCH": "1764633600"}):
            spec = package_spec(config := Project(self, config, files=files).config(), config.packages["example"], set())
        deb, rpm = spec["deb"], spec["rpm"]

        self.assertEqual(deb["description"], "An example\n First paragraph.\n .\n Second paragraph.")
        self.assertEqual(
            deb["changelog"],
            "example (1.2.3) unstable; urgency=medium\n\n  * Release 1.2.3.\n\n"
            " -- Example <example@example.com>  Tue, 02 Dec 2025 00:00:00 +0000\n",
        )
        license = "License: MIT\n Copyright (c) Example\n .\n Permission is granted.\n"
        self.assertTrue(deb["copyright"].endswith(license))
        self.assertIn("Source: https://example.com\n", deb["copyright"])
        self.assertEqual(rpm["url"], "https://example.com")
        self.assertEqual(
            rpm["changelog"], "* Tue Dec 02 2025 Example <example@example.com> - 1.2.3-1\n- Release 1.2.3.\n"
        )

    def test_deb_description_is_the_synopsis_without_a_long_description(self):
        self.assertEqual(package_spec(config := Project(self, PACKAGES).config(), config.packages["example"], set())["deb"]["description"], "An example")

    def test_rpm_scriptlets_keep_the_interpreter_and_escape_macros(self):
        config = PACKAGES.replace("[packages.example.rpm]", '[packages.example.rpm.scripts]\npost = "post.sh"\npreun = "preun.sh"\n')
        files = {"post.sh": "#!/bin/bash\necho 100%\n", "preun.sh": "echo bye\n"}
        scriptlets = package_spec(config := Project(self, config, files=files).config(), config.packages["example"], set())["rpm"]["scriptlets"]

        self.assertEqual(scriptlets, "%post -p /bin/bash\necho 100%%\n\n%preun\necho bye\n")



def write_tree(root, files, links=()):
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    for name, target in links:
        (root / name).symlink_to(target)


class PackagerTests(unittest.TestCase):
    def archive(self, spec, tree):
        with tempfile.TemporaryDirectory() as output:
            package.build("tar", "arm64", spec, tree, output)
            return (Path(output) / "example_1.2.3_linux_arm64.tar.gz").read_bytes()

    def test_tar_holds_the_tree_reproducibly(self):
        spec = package_spec(config := Project(self, PACKAGES).config(), config.packages["example"], set())
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory)
            write_tree(
                tree,
                {"usr/bin/example": "#!/bin/sh\n", "usr/share/man/man1/example.1": ".TH EXAMPLE 1\n"},
                [("usr/share/man/man1/ex.1", "example.1")],
            )
            (tree / "usr/bin/example").chmod(0o755)
            archive = self.archive(spec, tree)
            (tree / "usr/bin/example").touch()
            self.assertEqual(self.archive(spec, tree), archive)

        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            members = {member.name: member for member in tar.getmembers()}
        self.assertEqual(members["./usr/bin/example"].mode, 0o755)
        self.assertIn("./usr/share/man/man1/example.1.gz", members)
        self.assertEqual(members["./usr/share/man/man1/ex.1.gz"].linkname, "example.1.gz")
        metadata = {(member.mtime, member.uid, member.gid) for member in members.values()}
        self.assertEqual(metadata, {(spec["source_date_epoch"], 0, 0)})

    def test_rpm_owns_directories_named_after_the_package_and_empty_ones(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_tree(root, {"usr/bin/example": "", "usr/share/example/themes/dark.css": "", "etc/example/a.conf": ""})
            (root / "var/lib/state").mkdir(parents=True)
            owned = package.owned_directories(root, {"example"})
        self.assertEqual(
            owned, ["/etc/example", "/usr/share/example", "/usr/share/example/themes", "/var/lib/state"]
        )

    def test_platform_tree_accepts_a_flat_single_platform_export(self):
        amd64, arm64 = Arch.from_platform("linux/amd64"), Arch.from_platform("linux/arm64")
        with tempfile.TemporaryDirectory() as directory:
            trees = Path(directory)
            self.assertEqual(platform_tree(trees, amd64, (amd64,)), trees)
            (trees / "linux_amd64").mkdir()
            self.assertEqual(platform_tree(trees, amd64, (amd64,)), trees / "linux_amd64")
            self.assertEqual(platform_tree(trees, arm64, (amd64, arm64)), trees / "linux_arm64")

    def test_installed_paths_lists_files_and_rejects_special_files(self):
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory)
            write_tree(tree, {"usr/lib/sysusers.d/example.conf": ""}, [("usr/lib/link", "sysusers.d")])
            self.assertEqual(
                installed_paths(tree, "example"),
                {PurePosixPath("/usr/lib/sysusers.d/example.conf"), PurePosixPath("/usr/lib/link")},
            )
            os.mkfifo(tree / "fifo")
            with self.assertRaisesRegex(RuntimeError, "special file: /fifo"):
                installed_paths(tree, "example")


if __name__ == "__main__":
    unittest.main()
