"""The newest supported file under a prefix of an S3-compatible bucket."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import boto3
from botocore.awsrequest import AWSHTTPConnection, AWSHTTPConnectionPool, AWSHTTPSConnection, AWSHTTPSConnectionPool
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, SSLError

from luna_domain.contracts import FileFormat
from luna_domain.errors import ErrorCode, LunaError

from .databases import Login, ca_file, failure
from .egress import Target
from .files import format_of
from .table import Bounds

MOST_OBJECTS = 20_000
logging.getLogger("botocore").setLevel(logging.CRITICAL)
logging.getLogger("urllib3").setLevel(logging.CRITICAL)


@dataclass(frozen=True)
class Found:
    key: str
    marker: str
    etag: str
    bytes: int
    file_format: FileFormat


def _pin(client: Any, target: Target) -> None:
    """Connect to the checked address whatever name a request carries, including one from a redirect."""

    def connect(self: Any) -> Any:
        return target.dial()

    plain = type("PinnedConnection", (AWSHTTPConnection,), {"_new_conn": connect})
    secure = type("PinnedSecureConnection", (AWSHTTPSConnection,), {"_new_conn": connect})
    pools = {
        "http": type("PinnedPool", (AWSHTTPConnectionPool,), {"ConnectionCls": plain}),
        "https": type("PinnedSecurePool", (AWSHTTPSConnectionPool,), {"ConnectionCls": secure}),
    }
    client._endpoint.http_session._manager.pool_classes_by_scheme = pools


class Bucket:
    def __init__(self, target: Target, login: Login):
        self.name = login.database
        host = f"[{target.host}]" if ":" in target.host else target.host
        self._ca = ca_file(login)
        verify = self._ca.__enter__() if login.tls == "verify" else False
        self._s3 = boto3.client(
            "s3", endpoint_url=f"{'http' if login.tls == 'off' else 'https'}://{host}:{target.port}", verify=verify,
            aws_access_key_id=login.username, aws_secret_access_key=login.password, region_name=login.region or "us-east-1",
            config=Config(
                s3={"addressing_style": "path"}, retries={"max_attempts": 2, "mode": "standard"}, connect_timeout=10, read_timeout=60, proxies={},
                request_checksum_calculation="when_required", response_checksum_validation="when_required", ignore_configured_endpoint_urls=True,
            ),
        )
        _pin(self._s3, target)

    def __enter__(self) -> Bucket:
        return self

    def __exit__(self, *_: object) -> None:
        self._s3.close()
        with contextlib.suppress(Exception):
            self._ca.__exit__(None, None, None)

    @contextlib.contextmanager
    def guard(self) -> Iterator[None]:
        try:
            yield
        except ClientError as exc:
            code, status = str(exc.response.get("Error", {}).get("Code", "")), exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if code in ("NoSuchBucket", "NoSuchKey") or status == 404:
                raise failure(ErrorCode.SOURCE_NOT_FOUND) from None
            raise failure(ErrorCode.SOURCE_LOGIN_FAILED if status in (400, 401, 403) else ErrorCode.SOURCE_FAILED) from None
        except SSLError:
            raise failure(ErrorCode.SOURCE_TLS_FAILED) from None
        except (BotoCoreError, OSError):
            raise failure(ErrorCode.SOURCE_UNREACHABLE) from None

    def catalog(self) -> list[dict]:
        with self.guard():
            self._s3.list_objects_v2(Bucket=self.name, MaxKeys=1)
        return []

    def newest(self, prefix: str) -> Found | None:
        best: tuple[Any, str, dict] | None = None
        seen = 0
        with self.guard():
            for page in self._s3.get_paginator("list_objects_v2").paginate(Bucket=self.name, Prefix=prefix):
                for item in page.get("Contents", []):
                    seen += 1
                    if format_of(item["Key"]) and item["Size"] and (best is None or (item["LastModified"], item["Key"]) > best[:2]):
                        best = (item["LastModified"], item["Key"], item)
                if seen > MOST_OBJECTS:
                    raise LunaError(ErrorCode.LIMIT_EXCEEDED, f"There are more than {MOST_OBJECTS:,} files under this prefix. Choose a longer one.")
        if best is None:
            return None
        modified, key, item = best
        kind = format_of(key)
        assert kind
        return Found(key, f"{key}\n{item['ETag']}\n{item['Size']}\n{modified.isoformat()}", item["ETag"], item["Size"], kind)

    def fetch(self, found: Found, path: Path, bounds: Bounds) -> None:
        bounds.check_file(found.bytes)
        size = 0
        with self.guard(), path.open("wb") as handle:
            # The same bytes that were listed, or an error: the object may be replaced in between.
            body = self._s3.get_object(Bucket=self.name, Key=found.key, IfMatch=found.etag)["Body"]
            with contextlib.closing(body):
                for chunk in body.iter_chunks(1024 * 1024):
                    bounds.check_time()
                    size += len(chunk)
                    bounds.check_file(size)
                    handle.write(chunk)
