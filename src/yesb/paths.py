"""Portable object keys and staging paths that cannot escape their root."""

import re
from pathlib import Path


def safe_object_path(value):
    """Require portable, nonempty object-key components without normalization."""
    if not isinstance(value, str):
        raise RuntimeError(f"unsafe repository path: {value!r}")
    for part in value.split("/"):
        stem = part.split(".", 1)[0].upper()
        if (
            not re.fullmatch(r"[A-Za-z0-9_~+.-]+", part)
            or part in {".", ".."}
            or part.endswith(".")
            or stem in {"CON", "PRN", "AUX", "NUL"}
            or re.fullmatch(r"(?:COM|LPT)[1-9]", stem)
        ):
            raise RuntimeError(f"unsafe repository path: {value!r}")
    return value


def confined_path(root, relative):
    safe_object_path(relative)
    root = Path(root).resolve()
    path = root.joinpath(*relative.split("/"))
    if not path.resolve().is_relative_to(root):
        raise RuntimeError("repository path escapes its staging directory")
    return path
