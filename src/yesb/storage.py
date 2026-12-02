"""S3-compatible object storage (Cloudflare R2 by default)."""

import os
import time
import uuid
from pathlib import Path

from yesb.env import require_env
from yesb.paths import confined_path

IMMUTABLE = "public, max-age=31536000, immutable"


def _error_code(error):
    return getattr(error, "response", {}).get("Error", {}).get("Code")


class Bucket:
    """One bucket reached through boto3, configured from AWS_* variables."""

    def __init__(self, client, name):
        self.client = client
        self.name = name

    @classmethod
    def from_env(cls):
        import boto3

        env = require_env("AWS_ENDPOINT_URL", "AWS_BUCKET", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")
        client = boto3.client(
            "s3",
            endpoint_url=env["AWS_ENDPOINT_URL"],
            aws_access_key_id=env["AWS_ACCESS_KEY_ID"],
            aws_secret_access_key=env["AWS_SECRET_ACCESS_KEY"],
            region_name=os.environ.get("R2_REGION", "auto"),
        )
        return cls(client, env["AWS_BUCKET"])

    def upload_file(self, path, key):
        self.client.upload_file(str(path), self.name, key)
        print(f"  {key}")

    def upload_text(self, content, key):
        self.client.put_object(
            Bucket=self.name,
            Key=key,
            Body=content.encode(),
            ContentType="text/plain",
            CacheControl=IMMUTABLE,
        )
        print(f"  {key}")

    def download_optional(self, key, path):
        """Download an object; return False when it does not exist."""
        try:
            self.client.download_file(self.name, key, str(path))
        except Exception as error:
            if _error_code(error) in {"404", "NoSuchKey"}:
                return False
            raise
        return True

    def list(self, prefix, *, suffix=None):
        """List object keys below a prefix without reading their bodies."""
        normalized = prefix.strip("/") + "/"
        keys = []
        for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.name, Prefix=normalized):
            for item in page.get("Contents", []):
                key = item["Key"]
                if not key.endswith("/") and (suffix is None or key.endswith(suffix)):
                    keys.append(key)
        return keys

    def delete(self, keys):
        keys = list(keys)
        for start in range(0, len(keys), 1000):
            batch = keys[start : start + 1000]
            self.client.delete_objects(
                Bucket=self.name,
                Delete={"Objects": [{"Key": key} for key in batch], "Quiet": True},
            )

    def lock(self, key, *, max_age=1800):
        """Acquire an expiring single-writer lock; return its release function.

        Conditional creation makes competing publishers fail instead of
        publishing from stale metadata. A lock older than max_age seconds is
        taken over, which recovers from a crashed publisher.
        """
        token = uuid.uuid4().hex

        def release():
            owner = self.client.get_object(Bucket=self.name, Key=key)["Body"].read().decode()
            if owner == token:
                self.client.delete_object(Bucket=self.name, Key=key)
                print(f"Released publish lock: {key}")

        for _attempt in range(2):
            try:
                self.client.put_object(
                    Bucket=self.name, Key=key, Body=token.encode(), IfNoneMatch="*", ContentType="text/plain"
                )
                print(f"Acquired publish lock: {key}")
                return release
            except Exception as error:
                if _error_code(error) not in {"PreconditionFailed", "412"}:
                    raise
                head = self.client.head_object(Bucket=self.name, Key=key)
                age = time.time() - head["LastModified"].timestamp()
                if age <= max_age:
                    raise RuntimeError(f"publish lock is held: {key} ({int(max_age - age)}s remaining)") from error

            print(f"Taking over stale publish lock: {key}")
            try:
                self.client.put_object(
                    Bucket=self.name, Key=key, Body=token.encode(), IfMatch=head["ETag"], ContentType="text/plain"
                )
            except Exception as error:
                if _error_code(error) in {"PreconditionFailed", "412"}:
                    continue
                raise
            print(f"Acquired publish lock: {key}")
            return release
        raise RuntimeError(f"could not acquire publish lock: {key}")

    def upload_tree(self, root, *, allowed_keys, order, headers, skip_existing=()):
        """Upload a staged repository whose files exactly match allowed_keys."""
        root = Path(root)
        actual = set()
        for path in root.rglob("*"):
            if path.is_symlink() or not (path.is_file() or path.is_dir()):
                raise RuntimeError("refusing to upload nonregular repository entries")
            if path.is_file():
                key = path.relative_to(root).as_posix()
                confined_path(root, key)
                actual.add(key)
        if actual != set(allowed_keys):
            raise RuntimeError("repository upload differs from the approved publication manifest")
        skip_existing = set(skip_existing)
        paths = sorted((root / key for key in actual), key=lambda path: (order(path.relative_to(root)), str(path)))
        for path in paths:
            relative = path.relative_to(root)
            key = relative.as_posix()
            if key in skip_existing:
                print(f"  {key} (unchanged)")
                continue
            self.client.upload_file(str(path), self.name, key, ExtraArgs=headers(relative))
            print(f"  {key}")
