"""Steps shared by the APT and RPM repository publishers."""

import enum
import http.server
import os


class Mode(enum.Enum):
    PUBLISH = "publish"
    DRY_RUN = "dry-run"
    SERVE = "serve"


def require_helper_image(image, key):
    if image is None:
        raise RuntimeError(f"{key}: required to publish; pin a Yesb helper image by sha256 digest")
    return image


def reject_published_release(existing_keys, release_keys, package_name, version):
    """Reject a release when any of its immutable package objects already exist."""
    published = sorted(set(existing_keys).intersection(release_keys))
    if published:
        raise RuntimeError(f"{package_name} {version} is already published; existing object(s): {', '.join(published)}")


def release_marker_key(prefix, package_name, version):
    """Return the permanent marker key for a published package version."""
    return f"{prefix}/.published/{package_name}/{version}.published"


def write_release_marker(bucket, prefix, package_name, version):
    """Record a published version so it can never be republished."""
    bucket.upload_text(f"{package_name} {version}\n", release_marker_key(prefix, package_name, version))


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
