"""Steps shared by the APT and RPM repository publishers."""

import functools
import http.server
import os
import sys
import urllib.error
import urllib.request

from yesb.paths import safe_object_path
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


def release_markers(prefix, package_names, version):
    """The permanent marker keys of a published version, one per package."""
    return [f"{prefix}/.published/{name}/{version}.published" for name in package_names]


def release_state(existing, package_keys, marker_keys):
    """Return "new" or "published", or the keys of a partially published release."""
    release = {*package_keys, *marker_keys}
    present = release & set(existing)
    if not present:
        return "new"
    if present == release:
        return "published"
    return sorted(present)


def plan_release(context, plan, existing, packages, markers, name):
    """Record an already published or partial release; return whether to stage a new one.

    packages maps each package key to its local file.
    """
    state = release_state(existing, packages, markers)
    if state == "new":
        return True
    if state == "published":
        plan.actions += [Upload(key, path, Change.KEEP) for key, path in packages.items()]
        plan.actions += [Upload(marker, context.workdir / "marker", Change.KEEP) for marker in markers]
    else:
        plan.blockers.append(f"{name} is partially published; present: {' '.join(state)}")
    return False


def marker_uploads(context, markers, name):
    path = context.workdir / "marker"
    path.write_text(f"{name}\n")
    return [Upload(marker, path, Change.ADD, {"ContentType": "text/plain", "CacheControl": IMMUTABLE}) for marker in markers]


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


def archive_prefix(config, path):
    """Scope the shared redirect to the GitHub repository, independently of package names."""
    slug = config.github.repository.split("/")[1]
    return safe_object_path(f"{path}/{slug}")


def archive_path(config, path, version, filename):
    return safe_object_path(f"{archive_prefix(config, path)}/{config.github.tag_for(version)}/{filename}")


def check_redirect(context, plan, path, file):
    """Block unless public_base_url/path/<repo>/<tag>/<file> redirects to the GitHub release download."""
    config = context.config
    base = f"{config.bucket.url.rstrip('/')}/{archive_prefix(config, path)}/"
    target = f"https://github.com/{config.github.repository}/releases/download/"
    probe = f"{base}{config.github.tag}/{file}"
    if location(probe) != f"{target}{config.github.tag}/{file}":
        plan.blockers.append(f"history = github needs a redirect from {base}* to {target}* (checked {probe})")


# An address, not "localhost": busybox wget tries only ::1 for localhost.
HOST = "127.0.0.1"


def bind(port, handler):
    """An HTTP server on HOST: port, or the first free port from 8080 when port is None."""
    for candidate in [port] if port is not None else range(8080, 8180):
        try:
            return http.server.HTTPServer((HOST, candidate), handler)
        except OSError:
            continue
    raise RuntimeError(f"port {port} is in use; pass another --port" if port else "no free port in 8080-8179; pass --port")


def serve(directory, instructions, port=None):
    """Serve a staged repository on HOST until interrupted."""
    server = bind(port, functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(directory)))
    port = server.server_port
    print(f"serving http://{HOST}:{port}/ until Ctrl+C; test with:")
    for line in instructions(port):
        print(f"  {line}")
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
        server.shutdown()
