"""Steps shared by the APT and RPM repository publishers."""

import http.server
import os

from yesb.plan import Change, Upload
from yesb.process import check_tools
from yesb.storage import IMMUTABLE


def require_helper_image(image, key):
    if image is None:
        raise RuntimeError(f"{key}: required to publish; pin a Yesb helper image by sha256 digest")
    return image


def signing_key(context, plan):
    """Return GPG_KEY_ID, blocking the plan when it is unset and unsigned output is not allowed."""
    key = os.environ.get("GPG_KEY_ID")
    if key:
        check_tools("gpg")
    elif not context.allow_unsigned:
        plan.blockers.append("GPG_KEY_ID is required; pass --allow-unsigned to publish an unsigned repository")
    return key


def release_marker_key(prefix, package_name, version):
    """Return the permanent marker key for a published package version."""
    return f"{prefix}/.published/{package_name}/{version}.published"


def release_state(existing, package_keys, marker_key):
    """Return "new" or "published", or the keys of a partially published release."""
    release = {*package_keys, marker_key}
    present = release & set(existing)
    if not present:
        return "new"
    if present == release:
        return "published"
    return sorted(present)


def plan_release(context, plan, existing, packages, marker_key, name):
    """Record an already published or partial release; return whether to stage a new one.

    packages maps each package key to its local file.
    """
    state = release_state(existing, packages, marker_key)
    if state == "new":
        return True
    if state == "published":
        plan.actions += [Upload(key, path, Change.KEEP) for key, path in packages.items()]
        plan.actions.append(Upload(marker_key, context.workdir / "marker", Change.KEEP))
    else:
        plan.blockers.append(f"{name} is partially published; existing object(s): {', '.join(state)}")
    return False


def marker_upload(context, marker_key, name):
    path = context.workdir / "marker"
    path.write_text(f"{name}\n")
    return Upload(marker_key, path, Change.ADD, {"ContentType": "text/plain", "CacheControl": IMMUTABLE})


def serve(directory, instructions, port=8080):
    """Serve a staged repository until interrupted."""
    os.chdir(directory)
    print(f"Serving repository on http://0.0.0.0:{port}")
    print("Test with:\n")
    for line in instructions(port):
        print(f"  {line}")
    print("\nPress Ctrl+C to stop.")
    server = http.server.HTTPServer(("0.0.0.0", port), http.server.SimpleHTTPRequestHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
        server.shutdown()
