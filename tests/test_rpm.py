import gzip
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from support import MemoryBucket, Project

from yesb.helpers import container
from yesb.package import PORTABLE_REQUIRES
from yesb.plan import Context, Delete
from yesb.publish import rpm as rpm_publisher
from yesb.publish.rpm import find_rpms, load_existing_metadata
from yesb.repo.rpm import COMMON, RPMMD, build_repo, history_paths, metadata_records, retained_rpm_paths, validate_package_locations


class HistoryPathTests(unittest.TestCase):
    def test_root_legacy_and_repository_scoped_paths(self):
        paths = ["tool.rpm", "gh/v1/tool.rpm", "gh/tools/v1/tool.rpm"]
        self.assertEqual(history_paths(paths), paths)

    def test_invalid_archive_paths(self):
        for path in ["gh/../v1/tool.rpm", "gh//v1/tool.rpm", "gh/./v1/tool.rpm",
                     "other/tools/v1/tool.rpm", "gh/org/tools/v1/tool.rpm", "gh/tools/v1/tool.deb"]:
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                history_paths([path])


class RecordingBucket(MemoryBucket):
    def __init__(self, objects):
        super().__init__(objects)
        self.downloads = []

    def download_optional(self, key, path):
        self.downloads.append(key)
        return super().download_optional(key, path)


class PortableRequiresTests(unittest.TestCase):
    def test_rpms_keep_sonames_and_glibc_versions_only(self):
        # rpmbuild matches __requires_exclude as a POSIX extended regex; this one is also valid Python.
        exclude = re.compile(PORTABLE_REQUIRES.split(" ", 2)[2])
        requires = [
            "libc.so.6()(64bit)",
            "libc.so.6(GLIBC_2.34)(64bit)",
            "libcurl.so.4()(64bit)",
            "libcurl.so.4(CURL_OPENSSL_4)(64bit)",
            "libjson-glib-1.0.so.0(libjson-glib-1.0.so.0)(64bit)",
            "rtld(GNU_HASH)",
        ]
        kept = [require for require in requires if not exclude.search(require)]
        self.assertEqual(kept, ["libc.so.6()(64bit)", "libc.so.6(GLIBC_2.34)(64bit)", "libcurl.so.4()(64bit)", "rtld(GNU_HASH)"])


class RpmMetadataTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def indexes(self):
        files = {}
        entries = []
        for kind in ("primary", "filelists", "other"):
            body = gzip.compress(f"<{kind}/>".encode())
            digest = hashlib.sha256(body).hexdigest()
            href = f"repodata/{digest}-{kind}.xml.gz"
            files[f"rpm/{href}"] = body
            entries.append(
                f'<data type="{kind}"><checksum type="sha256">{digest}</checksum><location href="{href}"/></data>'
            )
        files["rpm/repodata/repomd.xml"] = (f'<repomd xmlns="{RPMMD}">' + "".join(entries) + "</repomd>").encode()
        return files

    def test_only_referenced_xml_indexes_are_downloaded(self):
        files = self.indexes()
        bucket = RecordingBucket({**files, "rpm/other-1-1.noarch.rpm": b"payload"})

        result = load_existing_metadata(bucket, "rpm", self.root, ["rpm/other-1-1.noarch.rpm"])

        self.assertEqual(result, self.root)
        self.assertEqual(set(bucket.downloads), set(files))

    def test_corrupt_or_missing_existing_metadata_fails(self):
        self.assertIsNone(load_existing_metadata(MemoryBucket(), "rpm", self.root, []))
        with self.assertRaisesRegex(RuntimeError, "refusing to drop"):
            load_existing_metadata(MemoryBucket(), "rpm", self.root, ["rpm/other-1-1.noarch.rpm"])
        corrupt = {key: body if key.endswith("repomd.xml") else b"corrupt" for key, body in self.indexes().items()}
        with self.assertRaisesRegex(RuntimeError, "checksum mismatch"):
            load_existing_metadata(MemoryBucket(corrupt), "rpm", self.root, ["rpm/other-1-1.noarch.rpm"])

    def test_only_exact_package_names_are_retired(self):
        keys = ["rpm/app-1.0-1.x86_64.rpm", "rpm/app-helper-1.0-1.x86_64.rpm", "rpm/other-2.0-1.aarch64.rpm"]
        self.assertEqual(
            retained_rpm_paths("rpm", keys, ["app"]),
            [
                "app-helper-1.0-1.x86_64.rpm",
                "other-2.0-1.aarch64.rpm",
            ],
        )
        for key in ("rpm/../escaped-1-1.noarch.rpm", "other/app-1-1.noarch.rpm", "rpm/app\nother-1-1.noarch.rpm"):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                retained_rpm_paths("rpm", [key], ["app"])

    def test_metadata_locations_must_stay_inside_repodata(self):
        for href in ("../outside", "https://example.org/primary", "/repodata/primary", "repodata/subdir/primary"):
            with self.subTest(href=href):
                repomd = self.root / "repomd.xml"
                repomd.write_text(
                    f'<repomd xmlns="{RPMMD}"><data type="primary"><location href="{href}"/></data></repomd>'
                )
                with self.assertRaises(RuntimeError):
                    metadata_records(repomd)


@unittest.skipUnless(shutil.which("rpmbuild") and shutil.which("createrepo_c"), "requires RPM test tools")
class RpmRepositoryIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.environment = patch.dict(os.environ, {"GPG_KEY_ID": ""})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def rpm(self, name, version):
        top = self.root / f"build-{name}-{version}"
        for folder in ("BUILD", "BUILDROOT", "RPMS", "SOURCES", "SPECS", "SRPMS"):
            (top / folder).mkdir(parents=True)
        spec = top / "SPECS/package.spec"
        spec.write_text(f"""Name: {name}
Version: {version}
Release: 1
Summary: Yesb integration fixture
License: MIT
BuildArch: noarch

%description
Yesb integration fixture.

%install
mkdir -p %{{buildroot}}/usr/share/{name}
echo fixture > %{{buildroot}}/usr/share/{name}/fixture

%files
/usr/share/{name}/fixture
""")
        subprocess.run(["rpmbuild", "-bb", "--define", f"_topdir {top}", str(spec)], check=True, capture_output=True)
        return next((top / "RPMS/noarch").glob("*.rpm"))

    def primary(self, root):
        href, _ = metadata_records(root / "repodata/repomd.xml")["primary"]
        with gzip.open(root / href) as body:
            return {
                entry.findtext(f"{{{COMMON}}}name"): (
                    entry.find(f"{{{COMMON}}}version").get("ver"),
                    entry.findtext(f"{{{COMMON}}}checksum"),
                )
                for entry in ET.parse(body).getroot()
            }

    def test_shared_repository_update_needs_no_old_rpm_payloads(self):
        packages = [self.rpm("app", "1.0"), self.rpm("app-helper", "1.0"), self.rpm("other", "2.0")]
        old = self.root / "old"
        build_repo(old, packages, "rpm", ["app"])
        original = self.primary(old / "rpm")
        files = {
            str(path.relative_to(old)): path.read_bytes() for path in (old / "rpm/repodata").iterdir() if path.is_file()
        }
        bucket = RecordingBucket(files)

        keys = [f"rpm/{path.name}" for path in packages]
        cache = load_existing_metadata(bucket, "rpm", self.root / "cache", keys)
        self.assertEqual(len(bucket.downloads), 4)
        current = self.rpm("app", "3.0")
        output = self.root / "new"
        build_repo(output, [current], "rpm", ["app"], existing_metadata=cache, existing_package_keys=keys)
        actual = self.primary(output / "rpm")
        self.assertEqual(actual["app"][0], "3.0")
        self.assertEqual(actual["other"], original["other"])
        self.assertEqual(actual["app-helper"], original["app-helper"])
        self.assertEqual(set(actual), {"app", "app-helper", "other"})
        self.assertEqual([path.name for path in (output / "rpm").glob("*.rpm")], [current.name])
        with self.assertRaises(RuntimeError):
            validate_package_locations(output / "rpm", [current.name])


RPM_PROJECT = f"""description = "An example"
maintainer = "Example <example@example.com>"
license = "MIT"

[build]
platforms = ["linux/amd64"]

[packages.example.rpm]

[bucket]
url = "https://packages.example.com"
origin = "example"

[repositories.rpm]
from = "bucket"
"""


@unittest.skipUnless(shutil.which("gpg"), "requires gpg")
class RpmSigningTests(unittest.TestCase):
    def test_a_signed_publication_blocks_unsigned_rpms(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        environment = patch.dict(os.environ, {"GNUPGHOME": home.name})
        environment.start()
        self.addCleanup(environment.stop)
        subprocess.run(
            ["gpg", "--batch", "--quiet", "--passphrase", "", "--quick-gen-key", "Test <t@example.com>", "ed25519"],
            check=True,
            capture_output=True,
        )
        os.environ["GPG_KEY_ID"] = "t@example.com"
        project = Project(self, RPM_PROJECT)
        config = project.config()
        name = config.artifacts["example.rpm.amd64"].file
        (project.root / "dist").mkdir()
        (project.root / "dist" / name).write_bytes(b"unsigned")
        workdir = tempfile.TemporaryDirectory()
        self.addCleanup(workdir.cleanup)

        plan = rpm_publisher.plan(Context(config, workdir.name, bucket=MemoryBucket()))

        self.assertEqual(plan.blockers, [f"{name}: not signed by GPG_KEY_ID; run yesb build with it set"])
        self.assertEqual(plan.actions, [])



def staged_repository(config, repo, existing_package_keys, existing_metadata, history=()):
    """The rpm helper's result: a staged tree and its manifest, a frozenset as validate_output returns."""
    files = {"rpm/repodata/repomd.xml": "repomd", **{f"rpm/{path.name}": "rpm" for path in find_rpms(config)}}
    for key, content in files.items():
        (repo / key).parent.mkdir(parents=True, exist_ok=True)
        (repo / key).write_text(content)
    return frozenset(files)


class HelperInputTests(unittest.TestCase):
    def test_helper_sees_the_package_file_time(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        package = Path(directory.name) / "example-1.0.0-1.x86_64.rpm"
        package.write_bytes(b"rpm")
        os.utime(package, (1700000000, 1700000000))
        with (
            patch.object(container, "require_helper_code"),
            patch.object(container, "exchange"),
            container._run_helper("rpm", "example/helper@sha256:" + "a" * 64, [package], {}) as (outputs, _),
        ):
            seen = (outputs.parent / "input/packages" / package.name).stat().st_mtime
        self.assertEqual(seen, 1700000000)


class RpmPlanTests(unittest.TestCase):
    def shared_plan(self, mode, output):
        history = f'history = "{mode}"\n' if mode else ""
        github = '\n[github]\nrepository = "o/example"\ntag = "v{version}"\nartifacts = ["rpm"]\n'
        project = Project(self, RPM_PROJECT + history + github,
                          files={"dist/example-1.2.3-1.x86_64.rpm": "rpm"})
        config = project.config()
        objects = {"rpm/other-1.2.3-1.x86_64.rpm": b"stored"}
        ctx = Context(config, project.root, allow_unsigned=True, bucket=MemoryBucket(objects))
        with (
            patch.dict(os.environ, {"GPG_KEY_ID": ""}),
            patch.object(rpm_publisher, "check_redirect"),
            patch.object(rpm_publisher, "stale_metadata", return_value=[]),
            patch.object(rpm_publisher, "load_existing_metadata", return_value=project.root),
            patch.object(rpm_publisher, "primary_packages", side_effect=[self.other, output]),
            patch.object(rpm_publisher, "stage", side_effect=staged_repository) as stage,
        ):
            plan = rpm_publisher.plan(ctx)
        self.assertFalse(plan.blockers)
        return stage.call_args.args[-1]

    other = [
        dict(name="other", version="1.2.3", href=path, sha256="a" * 64)
        for path in ("gh/v1/other-1-1.x86_64.rpm", "gh/tools/v2/other-2-1.aarch64.rpm",
                     "other-1.2.3-1.x86_64.rpm")
    ]

    def test_shared_rpm_history_is_independent_of_publisher_policy(self):
        for mode in (None, "bucket", "github"):
            with self.subTest(mode=mode):
                history = self.shared_plan(mode, self.other)
                self.assertCountEqual(history, [item["href"] for item in self.other[:2]])

    def test_refuses_lost_or_replaced_packages_from_another_project(self):
        for output in (self.other[1:], [*self.other[:2], dict(self.other[2], sha256="b" * 64)]):
            with self.assertRaisesRegex(RuntimeError, "other.*rpm"):
                self.shared_plan("bucket", output)

    def test_uploads_the_helper_tree_and_the_repo_file(self):
        project = Project(self, RPM_PROJECT)
        config = project.config()
        (project.root / "dist").mkdir()
        (project.root / "dist" / config.artifacts["example.rpm.amd64"].file).write_bytes(b"rpm")
        workdir = tempfile.TemporaryDirectory()
        self.addCleanup(workdir.cleanup)

        with patch.dict(os.environ, {"GPG_KEY_ID": ""}), patch.object(rpm_publisher, "stage", staged_repository):
            plan = rpm_publisher.plan(Context(config, workdir.name, allow_unsigned=True, bucket=MemoryBucket()))

        keys = {action.key for action in plan.actions}
        self.assertEqual(plan.blockers, [])
        self.assertLessEqual({"rpm/repodata/repomd.xml", "rpm/example.repo"}, keys)

    def test_deletes_index_files_older_than_the_previous_set(self):
        project = Project(self, RPM_PROJECT)
        config = project.config()
        (project.root / "dist").mkdir()
        (project.root / "dist" / config.artifacts["example.rpm.amd64"].file).write_bytes(b"rpm")
        body = gzip.compress(b"<metadata/>")
        previous = {f"rpm/repodata/previous-{kind}.xml.gz": body for kind in ("primary", "filelists", "other")}
        data = "".join(
            f'<data type="{kind}"><checksum type="sha256">{hashlib.sha256(body).hexdigest()}</checksum>'
            f'<location href="repodata/previous-{kind}.xml.gz"/></data>'
            for kind in ("primary", "filelists", "other")
        )
        repomd = f'<repomd xmlns="{RPMMD}">{data}</repomd>'.encode()
        older = {f"rpm/repodata/older-{kind}.xml.gz": b"old" for kind in ("primary", "filelists", "other")}
        objects = {"rpm/repodata/repomd.xml": repomd, **previous, **older, "rpm/example-0.9.0-1.x86_64.rpm": b"old"}
        workdir = tempfile.TemporaryDirectory()
        self.addCleanup(workdir.cleanup)

        with patch.dict(os.environ, {"GPG_KEY_ID": ""}), patch.object(rpm_publisher, "stage", staged_repository):
            plan = rpm_publisher.plan(Context(config, workdir.name, allow_unsigned=True, bucket=MemoryBucket(objects)))

        deleted = {action.key for action in plan.actions if isinstance(action, Delete)}
        self.assertEqual(deleted, {*older, "rpm/example-0.9.0-1.x86_64.rpm"})


if __name__ == "__main__":
    unittest.main()
