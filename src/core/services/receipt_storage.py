"""Authorized storage of encrypted bucket receipts."""
from __future__ import annotations

import base64
import hashlib
import logging
from dataclasses import replace
from datetime import datetime
from typing import Any, Callable, Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import ValidationError

from ..contracts import AuditService
from ..filesvc.buckets import BucketError, BucketUnavailable
from ..observability import observed
from ..pagination import PageOrder
from ..settings import Settings
from .receipt_bucket import COLLECTION, ReceiptBucket, ReceiptGrantIn
from .upload_quota import QuotaStore

log = logging.getLogger(__name__)
TORONTO = ZoneInfo("America/Toronto")


def academic_year(timestamp: int) -> int:
    date = datetime.fromtimestamp(timestamp, TORONTO)
    return date.year if date.month >= 9 else date.year - 1


class ReceiptIntegrityError(RuntimeError):
    pass


class ReceiptStore(Protocol):
    def get(self, collection: str, key: str, /) -> dict[str, Any] | None: ...
    def list(self, collection: str, /, **equals: Any) -> list[dict[str, Any]]: ...
    def update(self, collection: str, key: str,
               fn: Callable[[dict[str, Any] | None], dict[str, Any] | None], /) -> dict[str, Any] | None: ...


class ReceiptStorage:
    def __init__(self, store: ReceiptStore, settings: Settings, now: Callable[[], int], audit: AuditService,
                 *, academic_year: Callable[[int], int], bucket_store: QuotaStore | None = None):
        self.store, self.settings, self.now, self.audit = store, settings, now, audit
        self.academic_year = academic_year
        self.bucket = None
        bucket_settings = settings
        if settings.bucket_name and not settings.receipt_bucket:
            bucket_settings = replace(
                settings, receipt_bucket_uploads=settings.bucket_uploads, receipt_bucket=settings.bucket_name,
                receipt_bucket_key=settings.bucket_key, receipt_bucket_region=settings.bucket_region,
                receipt_bucket_rotation_days=settings.bucket_rotation_days,
                receipt_bucket_endpoint=settings.bucket_endpoint,
                receipt_bucket_internal_endpoint=settings.bucket_internal_endpoint,
            )
        if bucket_settings.receipt_bucket_uploads or bucket_settings.receipt_bucket:
            if bucket_store is None:
                raise RuntimeError("receipt bucket requires an application dbstore")
            self.bucket = ReceiptBucket(bucket_settings, bucket_store, now)

    def bucket_configuration(self) -> dict:
        return self.bucket.configuration() if self.bucket else {"enabled": False}

    def grant_bucket(self, club: str, actor: str, envelope: dict) -> dict:
        if not self.bucket:
            raise HTTPException(503, "encrypted receipt uploads are not configured")
        try:
            data = ReceiptGrantIn.model_validate(envelope)
        except ValidationError as exc:
            raise HTTPException(422, "invalid receipt encryption envelope") from exc
        return self.bucket.grant(club, actor, data)

    def complete_bucket(self, club: str, actor: str, upload_id: str) -> dict:
        if not self.bucket:
            raise HTTPException(503, "encrypted receipt uploads are not configured")
        try:
            reference = UUID(upload_id)
        except ValueError as exc:
            raise HTTPException(404, "unknown receipt upload") from exc
        record = self.bucket.pending(club, actor, reference)
        current = self.store.get("receipts", str(reference))
        if current and current.get("storage", {}).get("tier") == "bucket" and current["club_id"] == club:
            return {"id": str(reference), "sha256": current["sha256"]}
        if record.get("failed"):
            raise HTTPException(422, "receipt upload could not be verified; upload it again")
        if record.get("cleaned") or record["expires"] <= self.now():
            raise HTTPException(410, "receipt upload expired")

        def request(current):
            if not current or current.get("cleaned") or current.get("requested"):
                return None
            return {**current, "requested": True}

        self.bucket.store.update(COLLECTION, str(reference), request)
        return {"status": "verifying"}

    def verify_requested(self, limit: int = 50) -> dict[str, int]:
        counts = {"verified": 0, "failed": 0, "retrying": 0}
        if not self.bucket:
            return counts
        for record in self.bucket.store.page(
            COLLECTION, order_by=(PageOrder("expires", int), PageOrder("id", str)),
            after=None, limit=limit, equals={"requested": True},
        ):
            if record.get("cleaned") or record.get("failed") or record.get("verified"):
                continue
            try:
                self.verify_bucket(record["club_id"], record["by"], record["id"])
            except HTTPException as exc:
                if exc.status_code == 503:
                    log.warning("bucket receipt verification will retry for %s", record["id"])
                    counts["retrying"] += 1
                    continue
                field = "failed"
                log.warning("bucket receipt verification failed for %s", record["id"])
            else:
                field = "verified"

            def finish(current):
                if current is None or current.get("cleaned"):
                    return None
                return {**current, field: True, "requested": False}

            self.bucket.store.update(COLLECTION, record["id"], finish)
            counts[field] += 1
        return counts

    @observed("storage.upload")
    def verify_bucket(self, club: str, actor: str, upload_id: str) -> dict:
        if not self.bucket:
            raise HTTPException(503, "encrypted receipt uploads are not configured")
        try:
            reference = UUID(upload_id)
        except ValueError as exc:
            raise HTTPException(404, "unknown receipt upload") from exc
        record = self.bucket.pending(club, actor, reference)
        rid = str(reference)
        current = self.store.get("receipts", rid)
        if current and current.get("storage", {}).get("tier") == "bucket" and current["club_id"] == club:
            return {"id": rid, "sha256": current["sha256"]}
        if record.get("cleaned") or record["expires"] <= self.now():
            raise HTTPException(410, "receipt upload expired")
        try:
            version, raw = self.bucket.decrypt(record)
        except BucketUnavailable as exc:
            raise HTTPException(503, "bucket receipt verification temporarily unavailable") from exc
        except BucketError as exc:
            raise HTTPException(422, "receipt upload could not be verified") from exc
        digest = hashlib.sha256(raw).hexdigest()
        for old in self.store.list("receipts", club_id=club, sha256=digest):
            if old["id"] == rid:
                return {"id": rid, "sha256": digest}
            raise HTTPException(409, {"error": "duplicate receipt", "id": old["id"]})
        now = self.now()
        receipt = {"id": rid, "club_id": club, "sha256": digest, "by": actor, "at": now,
                   "transaction_id": None, "size": len(raw), "media_type": record["media_type"],
                   "academic_year": self.academic_year(now), "last_accessed_at": now,
                   "storage": {"tier": "bucket", "version": version,
                               "envelope": {key: record[key] for key in (
                                   "id", "key", "key_id", "wrapped_key", "nonce", "checksum", "size", "media_type"
                               )}}}
        if self.bucket.store.create_bucket_receipt(rid, receipt, now):
            self.audit.record(actor, "receipt.uploaded", f"club:{club}", None, None, {"receipt": rid, "sha256": digest})
        else:
            current = self.store.get("receipts", rid)
            if not current or current.get("storage", {}).get("tier") != "bucket" or current["club_id"] != club:
                raise HTTPException(409, "receipt upload conflict")
            digest = current["sha256"]
        return {"id": rid, "sha256": digest}

    @observed("storage.download")
    def read(self, reference: str, club_id: str) -> bytes | None:
        receipt = self.store.get("receipts", reference)
        if not receipt or receipt["club_id"] != club_id:
            return None
        storage = receipt.get("storage")
        if not storage or storage.get("tier") != "bucket":
            raise ReceiptIntegrityError("legacy receipt storage is no longer supported")
        if not self.bucket:
            raise ReceiptIntegrityError("receipt bucket is not configured")
        try:
            _, raw = self.bucket.decrypt(storage["envelope"], storage["version"])
        except BucketError as exc:
            raise ReceiptIntegrityError("bucket receipt could not be verified") from exc
        if len(raw) != receipt["size"] or hashlib.sha256(raw).hexdigest() != receipt["sha256"]:
            raise ReceiptIntegrityError("receipt content checksum mismatch")
        content = f"data:{receipt['media_type']};base64,{base64.b64encode(raw).decode('ascii')}"

        def accessed(current):
            if not current or current["club_id"] != club_id:
                raise FileNotFoundError(reference)
            return {**current, "last_accessed_at": max(self.now(), current.get("last_accessed_at", 0))}

        self.store.update("receipts", reference, accessed)
        return content.encode("ascii")
