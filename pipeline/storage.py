"""Object storage with retry-safe, verified uploads.

Two backends share one interface:
  * LocalStorage  - a folder on disk (tests and local runs)
  * S3Storage     - an S3 bucket (production, via GitHub Actions)

Uploads are idempotent: if an object already exists with the same SHA-256,
the upload is skipped. After every upload the object is read back (or its
metadata checked) and the checksum compared, so a partial or corrupted
upload is detected and retried instead of silently accepted.
"""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Callable, Protocol

log = logging.getLogger(__name__)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Storage(Protocol):
    def put_bytes(self, key: str, data: bytes, sha256: str) -> None: ...
    def get_bytes(self, key: str) -> bytes: ...
    def remote_sha256(self, key: str) -> str | None: ...


class LocalStorage:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        return self.root / key

    def put_bytes(self, key: str, data: bytes, sha256: str) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write to a temp file then rename: a crash never leaves a half file.
        fd, tmp = tempfile.mkstemp(dir=path.parent)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)

    def get_bytes(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def remote_sha256(self, key: str) -> str | None:
        path = self._path(key)
        return sha256_hex(path.read_bytes()) if path.exists() else None


class S3Storage:
    def __init__(self, bucket: str, prefix: str = ""):
        import boto3  # imported here so tests run without AWS libraries

        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.s3 = boto3.client("s3")

    def _key(self, key: str) -> str:
        return f"{self.prefix}/{key}" if self.prefix else key

    def put_bytes(self, key: str, data: bytes, sha256: str) -> None:
        # S3 validates ChecksumSHA256 server-side and rejects a mismatch.
        import base64

        self.s3.put_object(
            Bucket=self.bucket,
            Key=self._key(key),
            Body=data,
            ChecksumSHA256=base64.b64encode(bytes.fromhex(sha256)).decode(),
            Metadata={"sha256": sha256},
        )

    def get_bytes(self, key: str) -> bytes:
        obj = self.s3.get_object(Bucket=self.bucket, Key=self._key(key))
        return obj["Body"].read()

    def remote_sha256(self, key: str) -> str | None:
        from botocore.exceptions import ClientError

        try:
            head = self.s3.head_object(Bucket=self.bucket, Key=self._key(key))
        except ClientError as e:
            if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
                return None
            raise
        return head.get("Metadata", {}).get("sha256")


def storage_from_uri(uri: str) -> Storage:
    """'s3://bucket/prefix' or 'local:./data'."""
    if uri.startswith("s3://"):
        bucket, _, prefix = uri[5:].partition("/")
        return S3Storage(bucket, prefix)
    if uri.startswith("local:"):
        return LocalStorage(uri[6:])
    raise ValueError(f"Unknown storage URI: {uri}")


class UploadError(RuntimeError):
    pass


def put_verified(
    storage: Storage,
    key: str,
    data: bytes,
    attempts: int = 5,
    base_delay: float = 1.0,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Upload with retries and exponential backoff; verify by checksum.

    Safe to call again after an interruption: an object that is already
    present with the right checksum is not uploaded twice.
    Returns the SHA-256 of the data.
    """
    digest = sha256_hex(data)
    for attempt in range(1, attempts + 1):
        try:
            if storage.remote_sha256(key) == digest:
                log.info("skip %s (already uploaded, checksum matches)", key)
                return digest
            storage.put_bytes(key, data, digest)
            if storage.remote_sha256(key) != digest:
                raise UploadError(f"checksum mismatch after upload: {key}")
            log.info("uploaded %s (%d bytes, sha256=%s)", key, len(data), digest[:12])
            return digest
        except Exception as e:  # network errors, throttling, mismatches
            if attempt == attempts:
                raise UploadError(f"giving up on {key} after {attempts} attempts") from e
            delay = base_delay * 2 ** (attempt - 1)
            log.warning("upload %s failed (%s); retry %d in %.1fs", key, e, attempt, delay)
            sleep(delay)
    raise AssertionError("unreachable")
