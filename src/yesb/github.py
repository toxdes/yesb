"""GitHub releases through the REST API, authenticated by GH_TOKEN or GITHUB_TOKEN."""

import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.github.com"
UPLOADS = "https://uploads.github.com"


class _Reader:
    """A file that reports each chunk read to progress."""

    def __init__(self, file, progress):
        self.file, self.progress = file, progress

    def read(self, count=-1):
        chunk = self.file.read(count)
        if self.progress and chunk:
            self.progress(len(chunk))
        return chunk


class GitHub:
    """Releases of one repository, given as <owner>/<repo>."""

    def __init__(self, repository, token):
        self.repository = repository
        self.token = token

    @classmethod
    def from_env(cls, repository):
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        if not token:
            raise RuntimeError("not set: GH_TOKEN or GITHUB_TOKEN (export one or pass --env FILE)")
        return cls(repository, token)

    def _request(self, method, url, *, body=None, data=None, content_type="application/json", accept=None, length=None):
        """Return the response body, or None for 404 and 422 (a missing commit or ref)."""
        if body is not None:
            data = json.dumps(body).encode()
        headers = {
            "Accept": accept or "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if data is not None:
            headers["Content-Type"] = content_type
        if length is not None:
            headers["Content-Length"] = str(length)
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        # asset downloads redirect to another host, which must not receive the token
        request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code in (404, 422) and method == "GET":
                return None
            detail = error.read().decode(errors="replace")
            raise RuntimeError(f"GitHub {method} {url}: {error.code} {detail}") from None

    def _json(self, method, path, body=None):
        response = self._request(method, f"{API}/repos/{self.repository}{path}", body=body)
        return None if response is None else json.loads(response)

    def has_commit(self, sha):
        return self._json("GET", f"/commits/{sha}") is not None

    def has_tag(self, tag):
        return self._json("GET", f"/git/ref/tags/{urllib.parse.quote(tag)}") is not None

    def _release(self, tag):
        return self._json("GET", f"/releases/tags/{urllib.parse.quote(tag)}")

    def assets(self, tag, names):
        """Map each of names published on the release tagged tag to its SHA-256; None when there is no release."""
        release = self._release(tag)
        if release is None:
            return None
        assets, page = [], 1
        while batch := self._json("GET", f"/releases/{release['id']}/assets?per_page=100&page={page}"):
            assets += batch
            page += 1
        return {asset["name"]: self._sha256(asset) for asset in assets if asset["name"] in names}

    def _sha256(self, asset):
        """GitHub records digests for assets uploaded since mid-2025; hash older ones."""
        digest = asset.get("digest") or ""
        if digest.startswith("sha256:"):
            return digest.removeprefix("sha256:")
        content = self._request("GET", asset["url"], accept="application/octet-stream")
        return hashlib.sha256(content).hexdigest()

    def create_release(self, tag, commit):
        """Create the release with GitHub-generated notes, creating a missing tag at commit."""
        body = {"tag_name": tag, "name": tag, "generate_release_notes": True}
        if commit:
            body["target_commitish"] = commit
        self._json("POST", "/releases", body)

    def upload_asset(self, tag, path, progress=None):
        release = self._release(tag)
        if release is None:
            raise RuntimeError(f"GitHub {self.repository}: no release tagged {tag}")
        path = Path(path)
        query = urllib.parse.urlencode({"name": path.name})
        url = f"{UPLOADS}/repos/{self.repository}/releases/{release['id']}/assets?{query}"
        with path.open("rb") as file:
            self._request(
                "POST", url, data=_Reader(file, progress), content_type="application/octet-stream",
                length=path.stat().st_size,
            )
