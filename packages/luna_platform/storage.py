"""S3-compatible object storage. Keys are server-generated and never include user text."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from luna_domain.errors import ErrorCode, LunaError

from .settings import settings

CHUNK = 1024 * 1024


class _HashingReader:
    """Wraps a byte stream, hashing and enforcing a ceiling as it is read."""

    def __init__(self, source: BinaryIO, limit: int):
        self._source, self._limit = source, limit
        self._sha = hashlib.sha256()
        self.bytes = 0

    def read(self, size: int = -1) -> bytes:
        chunk = self._source.read(size)
        self.bytes += len(chunk)
        if self.bytes > self._limit:
            raise LunaError(ErrorCode.LIMIT_EXCEEDED, "The file is larger than the size reserved for it.")
        self._sha.update(chunk)
        return chunk

    @property
    def sha256(self) -> str:
        return self._sha.hexdigest()


class Storage:
    def __init__(self) -> None:
        s = settings()
        self.bucket = s.s3_bucket
        self._s3 = boto3.client(
            "s3", endpoint_url=s.s3_endpoint, aws_access_key_id=s.s3_access_key,
            aws_secret_access_key=s.s3_secret_key, region_name="us-east-1",
            config=Config(
                s3={"addressing_style": "path"}, retries={"max_attempts": 3, "mode": "standard"},
                connect_timeout=5, read_timeout=60, max_pool_connections=20,
                request_checksum_calculation="when_required", response_checksum_validation="when_required",
            ),
        )

    def ensure_bucket(self) -> None:
        try:
            self._s3.head_bucket(Bucket=self.bucket)
        except ClientError:
            self._s3.create_bucket(Bucket=self.bucket)

    def check(self) -> None:
        self._guard(lambda: self._s3.head_bucket(Bucket=self.bucket))

    def put_stream(self, key: str, source: BinaryIO, limit: int) -> tuple[int, str]:
        reader = _HashingReader(source, limit)
        self._guard(lambda: self._s3.upload_fileobj(reader, self.bucket, key))
        return reader.bytes, reader.sha256

    def put_file(self, key: str, path: Path) -> tuple[int, str]:
        """Upload, then read the object back and compare checksums before reporting success."""
        with path.open("rb") as handle:
            size, digest = self.put_stream(key, handle, path.stat().st_size)
        if self._digest(key) != digest:
            raise LunaError(ErrorCode.CHECKSUM_MISMATCH, "Stored bytes did not match what was written.")
        return size, digest

    def _digest(self, key: str) -> str:
        sha = hashlib.sha256()
        for chunk in self.stream(key):
            sha.update(chunk)
        return sha.hexdigest()

    def get_file(self, key: str, path: Path, expected_sha256: str) -> None:
        sha = hashlib.sha256()
        with path.open("wb") as handle:
            for chunk in self.stream(key):
                sha.update(chunk)
                handle.write(chunk)
        if sha.hexdigest() != expected_sha256:
            raise LunaError(ErrorCode.CHECKSUM_MISMATCH, "Stored bytes no longer match their recorded checksum.")

    def stream(self, key: str) -> Iterator[bytes]:
        body = self._guard(lambda: self._s3.get_object(Bucket=self.bucket, Key=key))["Body"]
        try:
            yield from body.iter_chunks(CHUNK)
        finally:
            body.close()

    def read(self, key: str, limit: int = 8 * CHUNK) -> bytes:
        data = b"".join(self.stream(key))
        if len(data) > limit:
            raise LunaError(ErrorCode.LIMIT_EXCEEDED, "This artifact is too large to display.")
        return data

    def delete(self, key: str) -> None:
        self._guard(lambda: self._s3.delete_object(Bucket=self.bucket, Key=key))

    def list(self, prefix: str) -> Iterator[tuple[str, object]]:
        pages = self._s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix)
        for page in pages:
            for item in page.get("Contents", []):
                yield item["Key"], item["LastModified"]

    @staticmethod
    def _guard(call):
        try:
            return call()
        except (BotoCoreError, ClientError) as exc:
            raise LunaError(ErrorCode.STORAGE_UNAVAILABLE, "File storage is not responding.") from exc


@lru_cache
def storage() -> Storage:
    return Storage()
