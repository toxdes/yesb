"""Lint built packages and AUR recipes in pinned helper images.

Errors and warnings fail unless [[lint.overrides]] accepts the tag.
"""

import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from yesb.helpers.container import require_helper_code, run_isolated
from yesb.publish import aur
from yesb.signing import export_public_key

# Lintian and rpmlint unpack the package into /tmp.
SCRATCH = "4g"


@dataclass(frozen=True)
class Finding:
    tool: str
    subject: str
    severity: str
    tag: str
    detail: str

    def __str__(self):
        return f"{self.tool}: {self.subject}: {self.severity}: {self.tag}{self.detail}"


@dataclass(frozen=True)
class Linter:
    tool: str
    command: tuple[str, ...]
    finding: re.Pattern
    exits: frozenset[int]

    def run(self, image, path, subject, keys=None):
        """Lint the file at path, with the OpenPGP keys in the keys directory trusted; return its findings."""
        command = [*self.command, f"/input/{path.name}"]
        inputs = {path.parent: "/input", **({keys: "/keys"} if keys else {})}
        result = run_isolated(image, command, inputs, scratch=SCRATCH)
        output = result.stdout + result.stderr
        if result.returncode not in self.exits:
            raise RuntimeError(f"{self.tool} failed on {subject} (exit {result.returncode}):\n{output.strip()}")
        findings = []
        for line in output.splitlines():
            match = self.finding.fullmatch(line.strip())
            if match:
                severity, tag, detail = match.groups()
                findings.append(Finding(self.tool, subject, severity, tag, detail))
        return findings


LINTIAN = Linter(
    "lintian", ("lintian", "--fail-on", "none"), re.compile(r"([EW]): \S+(?: \S+)?: (\S+)(.*)"), frozenset({0})
)
# rpm -K, which rpmlint runs, reads keys from a keyring; the image's is read-only, so use one in /tmp.
RPMLINT_WITH_KEYS = "; ".join((
    "set -e",
    "mkdir /tmp/keyring",
    "printf '%%_keyring fs\\n%%_keyringpath /tmp/keyring/\\n%%_rpmlock_path /tmp/rpm.lock\\n' > \"$HOME/.rpmmacros\"",
    'for key in /keys/*.asc; do if [ -e "$key" ]; then rpmkeys --import "$key"; fi; done',
    'exec rpmlint "$@"',
))
# rpmlint exits 64 when it reports errors and 66 when the score passes its threshold.
RPMLINT = Linter(
    "rpmlint", ("sh", "-c", RPMLINT_WITH_KEYS, "sh"), re.compile(r"\S+: ([EW]): (\S+)(.*)"), frozenset({0, 64, 66})
)
NAMCAP = Linter("namcap", ("namcap", "-m"), re.compile(r"\S+ \(\S+\) ([EW]): (\S+)(.*)"), frozenset({0}))


def lint(config):
    """Lint every built deb and rpm and every AUR recipe; return the findings and the tools that ran."""
    findings, tools = [], set()
    built = config.built()
    with tempfile.TemporaryDirectory(prefix="yesb-lint-keys-") as keys:
        # Without the signing key, rpmlint reports every signed RPM as unknown-key.
        if os.environ.get("GPG_KEY_ID"):
            export_public_key(os.environ["GPG_KEY_ID"], Path(keys) / "release.asc")
        for format, linter, image in (
            ("deb", LINTIAN, config.helper_images.apt), ("rpm", RPMLINT, config.helper_images.rpm)
        ):
            ids = [artifact.id for artifact in built if artifact.format == format]
            if ids:
                require_helper_code(image)
                tools.add(linter.tool)
                for path in config.output_paths(ids):
                    findings += linter.run(image, path, path.name, Path(keys))
    owners = config.having("aur")
    if owners:
        tools.add(NAMCAP.tool)
    with tempfile.TemporaryDirectory(prefix="yesb-lint-aur-") as workdir:
        for owner in owners:
            for package, pkgbuild in aur.recipes(config, owner):
                path = Path(workdir) / package.name / "PKGBUILD"
                path.parent.mkdir()
                path.write_text(pkgbuild)
                findings += NAMCAP.run(config.helper_images.aur, path, package.name)
    return findings, tools


def unaccepted(findings, overrides, tools):
    """Return the findings no override accepts, and the overrides for tools that ran that matched nothing."""
    accepted = {(override.tool, override.tag) for override in overrides}
    seen = {(finding.tool, finding.tag) for finding in findings}
    remaining = [finding for finding in findings if (finding.tool, finding.tag) not in accepted]
    unused = [
        override for override in overrides if override.tool in tools and (override.tool, override.tag) not in seen
    ]
    return remaining, unused
