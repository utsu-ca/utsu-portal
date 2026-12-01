"""Authorization and verification for ciphertext-only club receipt uploads."""
from __future__ import annotations

import base64
import hashlib
from typing import Callable, Literal
from urllib.parse import urlsplit
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from pydantic import BaseModel, Field

from ..filesvc.buckets import Bucket, BucketError, S3Bucket
from ..settings import Settings
from .uploads.bucket_keys import BucketKeys, key_id, public_key
from .upload_quota import QuotaStore

COLLECTION = "receipt_bucket_grants"
LIFETIME = 300


class ReceiptGrantIn(BaseModel):
    id: UUID
    size: int = Field(gt=0)
    media_type: Literal["image/jpeg", "image/png", "image/webp", "application/pdf"]
    nonce: str = Field(min_length=16, max_length=16)
    wrapped_key: str = Field(max_length=1024)
    checksum: str = Field(min_length=44, max_length=44)
    key_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _decode(value: str, size: int) -> bytes:
    data = base64.b64decode(value, validate=True)
    if len(data) != size or _b64(data) != value:
        raise ValueError("noncanonical or invalid envelope field")
    return data


def _matches_format(raw: bytes, media_type: str) -> bool:
    if media_type == "image/webp":
        return raw.startswith(b"RIFF") and raw[8:12] == b"WEBP"
    return raw.startswith({"image/jpeg": b"\xff\xd8\xff", "image/png": b"\x89PNG\r\n\x1a\n",
                           "application/pdf": b"%PDF-"}[media_type])


class ReceiptBucket:
    def __init__(self, settings: Settings, store: QuotaStore, now: Callable[[], int], bucket: Bucket | None = None):
        self.settings, self.store, self.now = settings, store, now
        if not settings.receipt_bucket or not settings.receipt_bucket_key:
            raise RuntimeError("receipt bucket requires PORTAL_RECEIPT_BUCKET and PORTAL_RECEIPT_BUCKET_KEY_FILE")
        endpoint = settings.receipt_bucket_endpoint
        if endpoint:
            url = urlsplit(endpoint)
            if (not url.hostname or url.username or url.password or url.path not in ("", "/") or url.query
                    or url.fragment or (url.scheme != "https" and not (
                        url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")
                    ))):
                raise RuntimeError("receipt bucket endpoint must be HTTPS (HTTP is allowed only for loopback tests)")
        internal = settings.receipt_bucket_internal_endpoint
        if internal:
            url = urlsplit(internal)
            if (not endpoint or not url.hostname or url.username or url.password or url.path not in ("", "/")
                    or url.query or url.fragment or (url.scheme != "https" and not (
                        url.scheme == "http" and settings.dev_admin and url.hostname == "bucket"
                    ))):
                raise RuntimeError("internal bucket endpoint must be HTTPS (HTTP is allowed for the dev bucket only)")
        key = serialization.load_pem_private_key(settings.receipt_bucket_key.encode(), password=None)
        if not isinstance(key, rsa.RSAPrivateKey) or key.key_size not in (2048, 3072, 4096):
            raise RuntimeError("receipt bucket requires a 2048, 3072 or 4096-bit RSA private key")
        if settings.receipt_bucket_rotation_days < 0:
            raise RuntimeError("bucket key rotation interval cannot be negative")
        self.key = key
        self.public_key = public_key(key)
        self.key_id = key_id(key)
        self.keys = BucketKeys(store, key, settings.receipt_bucket_rotation_days * 86400, now)
        self.bucket = bucket if bucket is not None else S3Bucket(
            settings.receipt_bucket, settings.receipt_bucket_region, endpoint, internal
        )

    def configuration(self) -> dict:
        if not self.settings.receipt_bucket_uploads:
            return {"enabled": False}
        return {"enabled": True, **self.upload_key()}

    def upload_key(self) -> dict:
        if not self.settings.receipt_bucket_rotation_days:
            return {"public_key": self.public_key}
        key = self.keys.current()
        return {"public_key": public_key(key), "key_id": key_id(key)}

    def grant_key(self, identifier: str | None) -> rsa.RSAPrivateKey:
        if self.settings.receipt_bucket_rotation_days:
            if not identifier:
                raise HTTPException(422, "upload encryption key ID is required")
            key = self.keys.for_grant(identifier)
            if key is None:
                raise HTTPException(409, "upload encryption key expired; retry the upload")
            return key
        if identifier and identifier != self.key_id:
            raise HTTPException(409, "upload encryption key expired; retry the upload")
        return self.key

    def grant(self, club: str, actor: str, data: ReceiptGrantIn) -> dict:
        if not self.settings.receipt_bucket_uploads:
            raise HTTPException(404, "bucket uploads disabled")
        if data.size > self.settings.max_receipt_bytes:
            raise HTTPException(413, "receipt too large")
        key = self.grant_key(data.key_id)
        try:
            _decode(data.nonce, 12)
            _decode(data.checksum, 32)
            _decode(data.wrapped_key, key.key_size // 8)
        except ValueError as exc:
            raise HTTPException(422, "invalid receipt encryption envelope") from exc
        upload_id = str(data.id)
        now = self.now()
        record = {**data.model_dump(mode="json"), "club_id": club, "by": actor,
                  "key_id": key_id(key), "key": f"receipts/v1/{upload_id}", "expires": now + LIFETIME}
        try:
            signed = self.bucket.sign(record["key"], data.checksum, data.size + 16, LIFETIME)
        except BucketError as exc:
            raise HTTPException(503, "receipt upload unavailable") from exc
        if self.store.get(COLLECTION, upload_id):
            raise HTTPException(409, "receipt upload ID already used")
        self.store.reserve_bucket_receipt(club, upload_id, data.size, now, record["expires"])
        if not self.store.create(COLLECTION, upload_id, record):
            raise HTTPException(409, "receipt upload ID already used")
        return signed

    def pending(self, club: str, actor: str, upload_id: UUID) -> dict:
        if not self.settings.receipt_bucket_uploads:
            raise HTTPException(404, "bucket uploads disabled")
        record = self.store.get(COLLECTION, str(upload_id))
        if not record or record["club_id"] != club or record["by"] != actor:
            raise HTTPException(404, "unknown receipt upload")
        return record

    def cleanup(self) -> dict[str, int]:
        now = self.now()
        counts = {"expired": 0, "committed": 0, "failed": 0}
        for candidate in self.store.list(COLLECTION):
            if candidate.get("cleaned") or candidate["expires"] + 60 > now:
                continue
            rid = candidate["id"]
            if self.store.get("receipts", rid):
                result = "committed"
            elif self.store.release_bucket_receipt(candidate["club_id"], rid, now):
                try:
                    self.bucket.purge(candidate["key"])
                except BucketError:
                    counts["failed"] += 1
                    continue
                result = "expired"
            else:
                continue
            # Retain a tombstone to prevent reissuing the same key after expiry.
            self.store.replace(COLLECTION, rid,
                               {"id": rid, "club_id": candidate["club_id"], "by": candidate["by"], "cleaned": True},
                               candidate.get("_rev", 0))
            counts[result] += 1
        return counts

    def decrypt(self, record: dict, version: str | None = None) -> tuple[str, bytes]:
        key = self.keys.for_read(record["key_id"])
        if key is None:
            raise BucketError("receipt encryption key unavailable")
        actual_version, ciphertext = self.bucket.read(record["key"], record["size"] + 16, version)
        if _b64(hashlib.sha256(ciphertext).digest()) != record["checksum"]:
            raise BucketError("receipt ciphertext checksum mismatch")
        try:
            raw_key = key.decrypt(_decode(record["wrapped_key"], key.key_size // 8),
                                       padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                                                    algorithm=hashes.SHA256(), label=None))
            if len(raw_key) != 32:
                raise ValueError("invalid receipt encryption key")
            raw = AESGCM(raw_key).decrypt(_decode(record["nonce"], 12), ciphertext,
                                          record.get("aad", f"utsu-receipt-v1:{record['id']}").encode("ascii"))
        except (InvalidTag, ValueError):
            raise BucketError("invalid receipt ciphertext") from None
        if len(raw) != record["size"] or not _matches_format(raw, record["media_type"]):
            raise BucketError("invalid receipt content")
        return actual_version, raw
