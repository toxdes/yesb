"""Steps shared by the APT and RPM repository publishers."""

import http.server
import os
import urllib.error
import urllib.request

from yesb.signing import export_public_key
from yesb.plan import Change, Upload
from yesb.process import check_tools
from yesb.storage import IMMUTABLE


def signing_key(context, plan):
    """Return GPG_KEY_ID, blocking the plan when it is unset and unsigned output is not allowed."""
    key = os.environ.get("GPG_KEY_ID")
    if key:
        check_tools("gpg")
    elif not context.allow_unsigned:
        plan.blockers.append("GPG_KEY_ID is required; pass --allow-unsigned to publish an unsigned repository")
    return key


PUBLIC_KEYS = ("pubkey.gpg", "pubkey.asc")


def export_public_keys(key_id, repo, prefix):
    """Write the armored public key as pubkey.asc and, for existing users, pubkey.gpg; return their keys."""
    export_public_key(key_id, repo / prefix / PUBLIC_KEYS[0])
    (repo / prefix / PUBLIC_KEYS[1]).write_bytes((repo / prefix / PUBLIC_KEYS[0]).read_bytes())
    return {f"{prefix}/{name}" for name in PUBLIC_KEYS}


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


def archived(context, version, file, sha256):
    """Whether the GitHub release for version holds file with this SHA-256."""
    published = context.releases.assets(context.config.github.tag_for(version), {file})
    return bool(published) and published.get(file) == sha256


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def location(url):
    """The Location a URL redirects to, or None."""
    try:
        urllib.request.build_opener(_NoRedirect).open(urllib.request.Request(url, method="HEAD"), timeout=30)
    except urllib.error.HTTPError as error:
        return error.headers.get("Location") if 300 <= error.code < 400 else None
    except urllib.error.URLError:
        return None
    return None


def check_redirect(context, plan, path, file):
    """Block unless public_base_url/path/<tag>/<file> redirects to the GitHub release download."""
    config = context.config
    base = f"{config.hosting.public_base_url.rstrip('/')}/{path}/"
    target = f"https://github.com/{config.github.repository}/releases/download/"
    probe = f"{base}{config.github.tag}/{file}"
    if location(probe) != f"{target}{config.github.tag}/{file}":
        plan.blockers.append(f"history = github needs a redirect from {base}* to {target}* (checked {probe})")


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
