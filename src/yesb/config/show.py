"""Write release.toml data back as TOML, with the defaults the parser applied."""

import json
import re

BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")


def render(data, defaults):
    """TOML for data, with each (table, key, value) in defaults written into its table and marked."""
    pending = {}
    for label, key, value in defaults:
        pending.setdefault(label, {}).setdefault(key, value)
    lines = []
    _table(lines, data, (), "", pending, array=False)
    for label, values in pending.items():
        lines += ["", f"[{label}]", *_defaults(values, {})]
    return "\n".join(lines).strip("\n") + "\n"


def _table(lines, table, path, label, pending, *, array):
    children = {key: value for key, value in table.items() if isinstance(value, dict) or _tables(value)}
    own = [f"{_key(key)} = {_value(value)}" for key, value in table.items() if key not in children]
    own += _defaults(pending.pop(label, {}), table)
    if path and (own or array or not children):
        name = ".".join(_key(part) for part in path)
        lines += ["", f"[[{name}]]" if array else f"[{name}]"]
    lines += own
    for key, value in children.items():
        child = f"{label}.{key}" if label else key
        if isinstance(value, dict):
            _table(lines, value, (*path, key), child, pending, array=False)
        else:
            for index, entry in enumerate(value):
                _table(lines, entry, (*path, key), f"{child}[{index}]", pending, array=True)


def _defaults(values, table):
    return [f"{_key(key)} = {_value(value)}  # default" for key, value in values.items() if key not in table]


def _tables(value):
    return isinstance(value, list) and value and all(isinstance(entry, dict) for entry in value)


def _key(key):
    return key if BARE_KEY.fullmatch(key) else json.dumps(key, ensure_ascii=False)


def _value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_value(entry) for entry in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_key(key)} = {_value(entry)}" for key, entry in value.items()) + "}"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    return str(value)
