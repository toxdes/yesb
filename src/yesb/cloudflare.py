"""Cloudflare cache purge and TTL settings for one zone."""

import json
import sys
import urllib.error
import urllib.request

from yesb.env import require_env

API = "https://api.cloudflare.com/client/v4"
TTL_SETTINGS = (("browser_cache_ttl", "Browser"), ("edge_cache_ttl", "Edge"))


def _request(method, path, token, body=None):
    request = urllib.request.Request(
        f"{API}{path}",
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        return json.load(error)


def _report(data, context):
    """Print API errors; return whether the call succeeded."""
    if data.get("success"):
        return True
    for error in data.get("errors", []):
        print(f"error: {context}: {error.get('message', error)}", file=sys.stderr)
    return False


def clean_hostname(name):
    """Accept a bare hostname or a URL and return the hostname."""
    name = name.strip().removeprefix("http://").removeprefix("https://").rstrip("/")
    if not name:
        raise RuntimeError("hostname is required")
    if any(char in name for char in " /?#"):
        raise RuntimeError(f"not a hostname: {name}")
    if "." not in name:
        raise RuntimeError(f"hostname must be fully qualified: {name}")
    if not all(char.isalnum() or char in ".-" for char in name):
        raise RuntimeError(f"hostname contains invalid characters: {name}")
    return name


def purge(hostname, *, dry_run=False):
    """Purge cached objects for one hostname, leaving the zone's other hosts intact."""
    env = require_env("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ZONE_ID")
    hostname = clean_hostname(hostname)
    path, body = f"/zones/{env['CLOUDFLARE_ZONE_ID']}/purge_cache", {"hosts": [hostname]}
    if dry_run:
        print(f"Dry run; would POST {API}{path} {json.dumps(body)}")
        return True
    ok = _report(_request("POST", path, env["CLOUDFLARE_API_TOKEN"], body), "purge")
    if ok:
        print("Cache purge queued")
    return ok


def show_ttl():
    env = require_env("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ZONE_ID")
    ok = True
    for key, label in TTL_SETTINGS:
        data = _request("GET", f"/zones/{env['CLOUDFLARE_ZONE_ID']}/settings/{key}", env["CLOUDFLARE_API_TOKEN"])
        if _report(data, key):
            print(f"{label} cache TTL: {data['result']['value']}")
        else:
            ok = False
    return ok


def set_ttl():
    """Set browser and edge TTLs from CLOUDFLARE_BROWSER_TTL and CLOUDFLARE_EDGE_TTL."""
    env = require_env("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ZONE_ID", "CLOUDFLARE_BROWSER_TTL", "CLOUDFLARE_EDGE_TTL")
    values = {"browser_cache_ttl": env["CLOUDFLARE_BROWSER_TTL"], "edge_cache_ttl": env["CLOUDFLARE_EDGE_TTL"]}
    ok = True
    for key, label in TTL_SETTINGS:
        data = _request(
            "PATCH", f"/zones/{env['CLOUDFLARE_ZONE_ID']}/settings/{key}", env["CLOUDFLARE_API_TOKEN"], {"value": int(values[key])}
        )
        if _report(data, key):
            print(f"{label} cache TTL set to {values[key]}")
        else:
            ok = False
    return ok
