"""Helper images this yesb version uses by default, and the code they must run."""

import ast
import hashlib
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[2]
ENTRY_POINTS = ("yesb.helpers.runner", "yesb.helpers.rpm_sign_adapter", "yesb.package")

# Filled when the images are pushed for a release. None means the key is required.
DEFAULT_IMAGES = {
    "deb": "docker.io/toxdes/yesb-apt-helper@sha256:6e840529d8c6be4e260f7ed72eb7bed92d692f11bc554563e3853a9d6e67773b",
    "rpm": "docker.io/toxdes/yesb-rpm-helper@sha256:f7f505d0cdf3e470bd452c25a15e04bddd3ebd373ae13131e9e043e7e0c5eaef",
    "aur": "docker.io/toxdes/yesb-aur-helper@sha256:8622342d22190d8ba52f9a2b977fc875c7ab92e806901d0e729af912ba2140fb",
}
# code_hash() of the code the default deb and rpm images run.
DEFAULT_CODE = "87256caab66be94299e0306bec001469e569ef79c9d3ee9a16dceda24ab48fd0"


def module_path(module):
    path = SOURCE_ROOT / module.replace(".", "/")
    return path / "__init__.py" if path.is_dir() else path.with_suffix(".py")


def imported_modules(module):
    """The yesb modules that module imports, at any depth in the file."""
    for node in ast.walk(ast.parse(module_path(module).read_text())):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module] + [f"{node.module}.{alias.name}" for alias in node.names]
        else:
            continue
        for name in names:
            if name.startswith("yesb.") and module_path(name).is_file():
                yield name


def code_hash():
    """SHA-256 of the yesb modules the deb and rpm helpers run."""
    seen, pending = set(), list(ENTRY_POINTS)
    while pending:
        module = pending.pop()
        if module not in seen:
            seen.add(module)
            pending.extend(imported_modules(module))
            # Python runs each parent package's __init__ too. yesb/__init__.py holds only the version.
            package = module.rpartition(".")[0]
            if package != "yesb" and module_path(package).is_file():
                pending.append(package)
    digest = hashlib.sha256()
    for module in sorted(seen):
        digest.update(f"{module}\0".encode() + module_path(module).read_bytes() + b"\0")
    return digest.hexdigest()
