"""S3-compatible object storage, such as Cloudflare R2 or AWS S3."""

import os
import sys
import time
import uuid

from yesb.env import require_env

IMMUTABLE = "public, max-age=31536000, immutable"


def _error_code(error):
    return getattr(error, "response", {}).get("Error", {}).get("Code")


class Bucket:
    """One bucket reached through boto3."""

    def __init__(self, client, name):
        self.client = client
        self.name = name

    @classmethod
    def from_env(cls):
        """Use boto3's own lookup: AWS_* variables, AWS_PROFILE, or ~/.aws. Region defaults to auto, as R2 needs."""
        import boto3
        import botocore.config

        bucket = require_env("AWS_BUCKET")["AWS_BUCKET"]
        session = boto3.session.Session()
        if session.get_credentials() is None:
            raise RuntimeError("no storage credentials: set AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY, or AWS_PROFILE")
        region = session.region_name or os.environ.get("AWS_REGION") or "auto"
        # Standard retries back off on throttling, such as R2 429s and MinIO SlowDown 503s.
        retries = botocore.config.Config(retries={"mode": "standard", "max_attempts": 10})
        return cls(session.client("s3", region_name=region, config=retries), bucket)

    def upload_file(self, path, key, headers=None, progress=None):
        self.client.upload_file(str(path), self.name, key, ExtraArgs=dict(headers or {}), Callback=progress)

    def read_text_optional(self, key):
        """Return an object's text, or None when it does not exist."""
        try:
            return self.client.get_object(Bucket=self.name, Key=key)["Body"].read().decode()
        except Exception as error:
            if _error_code(error) in {"404", "NoSuchKey"}:
                return None
            raise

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

        for _attempt in range(2):
            try:
                self.client.put_object(
                    Bucket=self.name, Key=key, Body=token.encode(), IfNoneMatch="*", ContentType="text/plain"
                )
                return release
            except Exception as error:
                if _error_code(error) not in {"PreconditionFailed", "412"}:
                    raise
                head = self.client.head_object(Bucket=self.name, Key=key)
                age = time.time() - head["LastModified"].timestamp()
                if age <= max_age:
                    raise RuntimeError(f"publish lock is held: {key} ({int(max_age - age)}s remaining)") from error

            print(f"warning: taking over the stale publish lock {key} ({int(age)}s old)", file=sys.stderr)
            try:
                self.client.put_object(
                    Bucket=self.name, Key=key, Body=token.encode(), IfMatch=head["ETag"], ContentType="text/plain"
                )
            except Exception as error:
                if _error_code(error) in {"PreconditionFailed", "412"}:
                    continue
                raise
            return release
        raise RuntimeError(f"could not acquire publish lock: {key}")
