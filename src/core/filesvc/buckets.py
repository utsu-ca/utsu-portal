"""Minimal versioned object-store transport for encrypted browser uploads."""
from __future__ import annotations

from typing import Any, Protocol


class BucketError(RuntimeError):
    pass


class Bucket(Protocol):
    def sign(self, key: str, checksum: str, size: int, lifetime: int) -> dict[str, Any]: ...
    def read(self, key: str, size: int, version: str | None = None) -> tuple[str, bytes]: ...
    def purge(self, key: str) -> None: ...


class S3Bucket:
    def __init__(self, bucket: str, region: str, endpoint: str | None):
        import boto3
        from botocore.config import Config
        from botocore.exceptions import BotoCoreError, ClientError

        self.errors = (BotoCoreError, ClientError, OSError)
        self.bucket = bucket
        self.client = boto3.client(
            "s3", region_name=region, endpoint_url=endpoint,
            config=Config(signature_version="s3v4", connect_timeout=3, read_timeout=8,
                          retries={"total_max_attempts": 2},
                          s3={"addressing_style": "path"} if endpoint else None),
        )

    def sign(self, key: str, checksum: str, size: int, lifetime: int) -> dict[str, Any]:
        try:
            url = self.client.generate_presigned_url(
                "put_object", Params={"Bucket": self.bucket, "Key": key, "ChecksumSHA256": checksum,
                                      "ContentLength": size, "ContentType": "application/octet-stream",
                                      "IfNoneMatch": "*"}, ExpiresIn=lifetime,
            )
        except self.errors:
            raise BucketError("bucket grant unavailable") from None
        return {"url": url, "headers": {"Content-Type": "application/octet-stream", "If-None-Match": "*",
                                       "x-amz-checksum-sha256": checksum}}

    def read(self, key: str, size: int, version: str | None = None) -> tuple[str, bytes]:
        try:
            kwargs = {"VersionId": version} if version else {}
            response = self.client.get_object(Bucket=self.bucket, Key=key, **kwargs)
            body = response["Body"]
            try:
                actual = response.get("VersionId")
                if not actual or actual == "null" or (version and actual != version):
                    raise BucketError("unexpected or unversioned bucket object")
                if response["ContentLength"] != size:
                    raise BucketError("unexpected bucket object size")
                data = body.read(size + 1)
                if len(data) != size:
                    raise BucketError("unexpected bucket object size")
                return actual, data
            finally:
                body.close()
        except self.errors:
            raise BucketError("bucket object unavailable") from None

    def purge(self, key: str) -> None:
        try:
            pages = self.client.get_paginator("list_object_versions").paginate(Bucket=self.bucket, Prefix=key)
            for page in pages:
                objects = [{"Key": entry["Key"], "VersionId": entry["VersionId"]}
                           for field in ("Versions", "DeleteMarkers") for entry in page.get(field, [])
                           if entry["Key"] == key]
                if objects and self.client.delete_objects(Bucket=self.bucket, Delete={"Objects": objects}).get("Errors"):
                    raise BucketError("bucket cleanup incomplete")
        except self.errors:
            raise BucketError("bucket cleanup unavailable") from None
