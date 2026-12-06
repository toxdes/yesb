"""Lint built packages and AUR recipes in pinned helper images.

Errors and warnings fail unless [[package.lint.overrides]] accepts the tag.
"""

import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from yesb.helpers.container import require_helper_version, run_isolated
from yesb.publish import aur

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

    def run(self, image, path, subject):
        """Lint the file at path; return its findings."""
        command = [*self.command, f"/input/{path.name}"]
        result = run_isolated(image, command, {path.parent: "/input"}, scratch=SCRATCH)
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
# rpmlint exits 64 when it reports errors and 66 when the score passes its threshold.
RPMLINT = Linter("rpmlint", ("rpmlint",), re.compile(r"\S+: ([EW]): (\S+)(.*)"), frozenset({0, 64, 66}))
NAMCAP = Linter("namcap", ("namcap", "-m"), re.compile(r"\S+ \(\S+\) ([EW]): (\S+)(.*)"), frozenset({0}))


def require_image(image, key):
    if image is None:
        raise RuntimeError(f"{key}: required to lint; pin a Yesb helper image by sha256 digest")
    return image


def lint(config):
    """Lint every built deb and rpm and every AUR recipe; return the findings and the tools that ran."""
    findings, tools = [], set()
    built = config.built()
    for format, linter, section in (("deb", LINTIAN, config.deb), ("rpm", RPMLINT, config.rpm)):
        ids = [artifact.id for artifact in built if artifact.format == format]
        if ids:
            image = require_image(section.helper_image, f"{format}.helper_image")
            require_helper_version(image)
            tools.add(linter.tool)
            for path in config.output_paths(ids):
                findings += linter.run(image, path, path.name)
    if config.aur:
        tools.add(NAMCAP.tool)
        with tempfile.TemporaryDirectory(prefix="yesb-lint-aur-") as workdir:
            for name, pkgbuild in aur.recipes(config, config.hosting.aur.maintainer):
                path = Path(workdir) / name / "PKGBUILD"
                path.parent.mkdir()
                path.write_text(pkgbuild)
                findings += NAMCAP.run(config.aur.srcinfo_helper_image, path, name)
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
