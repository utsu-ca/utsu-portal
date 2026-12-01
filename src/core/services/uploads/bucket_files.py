"""Encrypted direct uploads for account scans, AGM scans, and banking cheques."""
from __future__ import annotations

import base64
import hashlib
import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Literal
from uuid import UUID
from urllib.parse import urlsplit

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from ... import security
from ...filesvc.buckets import Bucket, BucketError, BucketUnavailable
from ...access.permissions import PERM_AGM_RSVP
from ...pagination import PageOrder
from .bucket_refs import PREFIX, parse_reference, references
from .bucket_keys import key_id
from ..receipt_bucket import LIFETIME, ReceiptBucket, ReceiptGrantIn, _decode

if TYPE_CHECKING:
    from ...context import Context

log = logging.getLogger("core.services.bucket_files")
COLLECTION = "bucket_uploads"
PURPOSES = Literal["identity", "recovery", "agm", "cheque"]
ATTACH_WINDOW = 600


class RecoveryAuthorization(BaseModel):
    challenge: str = Field("", max_length=2048)
    username: str = Field("", max_length=320)
    student_number_trunc: str = Field("", max_length=4)
    completion_token: str = Field("", max_length=2048)


class FileGrantIn(ReceiptGrantIn, RecoveryAuthorization):
    purpose: PURPOSES


class BucketFiles(ReceiptBucket):
    def __init__(self, ctx: Context, bucket: Bucket | None = None):
        self.ctx = ctx
        s = ctx.settings
        if not s.bucket_name or not s.bucket_key:
            raise RuntimeError("bucket uploads require PORTAL_BUCKET and PORTAL_BUCKET_KEY_FILE")
        settings = replace(s, receipt_bucket=s.bucket_name, receipt_bucket_key=s.bucket_key,
                           receipt_bucket_rotation_days=s.bucket_rotation_days,
                           receipt_bucket_endpoint=s.bucket_endpoint, receipt_bucket_region=s.bucket_region,
                           receipt_bucket_internal_endpoint=s.bucket_internal_endpoint,
                           receipt_bucket_uploads=s.bucket_uploads)
        super().__init__(settings, ctx.upload_quotas, ctx.now, bucket)

    def configuration(self) -> dict:
        return {"enabled": self.ctx.settings.bucket_uploads,
                **(self.upload_key() if self.ctx.settings.bucket_uploads else {})}

    def authorize(self, data: FileGrantIn, uid: str) -> dict:
        if not self.ctx.settings.bucket_uploads:
            raise HTTPException(404, "bucket uploads disabled")
        limit = self.ctx.settings.max_cheque_bytes if data.purpose == "cheque" else self.ctx.settings.max_image_bytes
        if data.size > limit:
            raise HTTPException(413, "file too large")
        if data.purpose != "cheque" and data.media_type == "application/pdf":
            raise HTTPException(422, "a scan must be JPEG, PNG or WebP")
        if data.purpose == "cheque" and data.media_type != "application/pdf":
            raise HTTPException(422, "the void cheque must be a PDF file")
        key = self.grant_key(data.key_id)
        try:
            _decode(data.nonce, 12)
            _decode(data.checksum, 32)
            _decode(data.wrapped_key, key.key_size // 8)
        except ValueError as exc:
            raise HTTPException(422, "invalid file encryption envelope") from exc
        rid, now = str(data.id), self.ctx.now()
        record = {**data.model_dump(mode="json", exclude={"challenge", "username", "student_number_trunc", "completion_token"}),
                  "uuid": uid, "key": f"files/v1/{rid}", "key_id": key_id(key), "state": "pending",
                  "aad": f"utsu-file-v1:{data.purpose}:{rid}", "expires": now + LIFETIME}
        try:
            signed = self.bucket.sign(record["key"], data.checksum, data.size + 16, LIFETIME)
        except BucketError as exc:
            log.exception("bucket upload signing failed")
            raise HTTPException(503, "bucket upload unavailable") from exc
        if self.store.get(COLLECTION, rid):
            raise HTTPException(409, "upload ID already used")
        self.store.reserve_bucket_upload(uid, rid, data.size, now, record["expires"] + ATTACH_WINDOW)
        if not self.store.create(COLLECTION, rid, record):
            raise HTTPException(409, "upload ID already used")
        self.ctx.audit.record(uid, "file.upload_authorized", f"upload:{rid}", None, None,
                              {"purpose": data.purpose, "size": data.size})
        if data.purpose == "recovery":
            signed["completion_token"] = security.sign_token(
                self.ctx.settings.secret, f"{uid}:{rid}", LIFETIME + ATTACH_WINDOW, "bucket-complete"
            )
        return signed

    def complete(self, record: dict) -> dict:
        if not self.ctx.settings.bucket_uploads:
            raise HTTPException(404, "bucket uploads disabled")
        if record["state"] == "ready":
            return {"reference": self.reference(record)}
        if record["state"] == "failed":
            raise HTTPException(422, "file upload could not be verified; upload it again")
        if record["expires"] <= self.ctx.now():
            raise HTTPException(410, "file upload expired")
        def request(current):
            if not current or current["state"] != "pending" or current.get("requested"):
                return None
            return {**current, "requested": True}
        self.store.update(COLLECTION, record["id"], request)
        return {"status": "verifying"}

    def verify_requested(self, limit: int = 50) -> dict[str, int]:
        counts = {"verified": 0, "failed": 0, "retrying": 0}
        for record in self.store.page(
            COLLECTION, order_by=(PageOrder("expires", int), PageOrder("id", str)), after=None, limit=limit,
            equals={"state": "pending", "requested": True},
        ):
            try:
                self.verify(record)
            except HTTPException as exc:
                if exc.status_code in (409, 503):
                    log.warning("bucket file verification will retry for %s", record["id"])
                    counts["retrying"] += 1
                    continue
                def fail(current):
                    if not current or current["state"] != "pending":
                        return None
                    return {**current, "state": "failed"}
                self.store.update(COLLECTION, record["id"], fail)
                log.warning("bucket file verification failed for %s", record["id"])
                counts["failed"] += 1
            else:
                counts["verified"] += 1
        return counts

    def verify(self, record: dict) -> dict:
        if record["expires"] <= self.ctx.now():
            raise HTTPException(410, "file upload expired")
        try:
            version, raw = self.decrypt(record)
        except BucketUnavailable as exc:
            raise HTTPException(503, "bucket upload verification temporarily unavailable") from exc
        except BucketError as exc:
            log.warning("bucket upload verification failed for %s", record["id"])
            raise HTTPException(422, "file upload could not be verified") from exc
        ready = {**record, "state": "ready", "version": version, "sha256": hashlib.sha256(raw).hexdigest(),
                 "attach_until": self.ctx.now() + ATTACH_WINDOW}
        if not self.store.replace(COLLECTION, record["id"], ready, record.get("_rev", 0)):
            current = self.store.get(COLLECTION, record["id"])
            if not current or current["state"] != "ready":
                raise HTTPException(409, "upload changed; retry completion")
            ready = current
        self.ctx.audit.record(record["uuid"], "file.upload_verified", f"upload:{record['id']}")
        return ready

    @staticmethod
    def reference(record: dict) -> str:
        return f"{PREFIX}{record['id']}:{record['size']}"

    def record(self, value: str) -> dict:
        try:
            parsed = parse_reference(value)
        except ValueError as exc:
            raise HTTPException(422, "invalid bucket file reference") from exc
        if parsed is None:
            raise HTTPException(422, "expected a bucket file reference")
        record = self.store.get(COLLECTION, parsed[0])
        if not record or record["state"] != "ready" or record["size"] != parsed[1]:
            raise HTTPException(422, "file upload is not ready")
        return record

    def read(self, value: str) -> str:
        record = self.record(value)
        try:
            _, raw = self.decrypt(record, record["version"])
        except BucketError as exc:
            log.exception("bucket file read failed")
            raise HTTPException(503, "file unavailable or failed integrity verification") from exc
        if hashlib.sha256(raw).hexdigest() != record["sha256"]:
            raise HTTPException(503, "file failed integrity verification")
        return f"data:{record['media_type']};base64,{base64.b64encode(raw).decode('ascii')}"

    def cleanup(self) -> dict[str, int]:
        # A ready object may have been attached by a request whose final response
        # was lost. Parent records, not completion responses, decide retention.
        used = {value for collection in ("media", "agm_media", "financial_profiles", "sap_banking")
                for doc in self.store.list(collection) for value in references(doc)}
        counts = {"expired": 0, "failed": 0}
        now = self.ctx.now()
        for record in self.store.list(COLLECTION):
            if record["state"] == "deleted":
                continue
            deadline = record.get("attach_until", record["expires"])
            if deadline + 3600 > now or self.reference(record) in used:
                continue
            if not self.store.release_bucket_upload(record["uuid"], record["id"], now):
                continue
            try:
                self.bucket.purge(record["key"])
            except BucketError:
                log.exception("expired bucket upload cleanup failed")
                counts["failed"] += 1
                continue
            if self.store.replace(COLLECTION, record["id"],
                                  {"id": record["id"], "state": "deleted", "uuid": record["uuid"]},
                                  record.get("_rev", 0)):
                counts["expired"] += 1
        return counts


def get_bucket_files(ctx: Context) -> BucketFiles | None:
    service = ctx.services.get("bucket_files")
    if service is None and (ctx.settings.bucket_uploads or ctx.settings.bucket_name):
        service = BucketFiles(ctx)
        ctx.services["bucket_files"] = service
    return service


def accept_reference(ctx: Context, value: str, uid: str, purpose: str) -> str:
    if not value.startswith(PREFIX):
        if not ctx.settings.bucket_uploads:
            raise HTTPException(503, "encrypted file uploads are not configured")
        raise HTTPException(422, "use an encrypted file upload grant")
    service = get_bucket_files(ctx)
    if service is None:
        raise HTTPException(503, "bucket storage is not configured")
    record = service.record(value)
    if record["uuid"] != uid or record["purpose"] != purpose:
        raise HTTPException(403, "file upload belongs to another account or purpose")
    if record["attach_until"] <= ctx.now():
        raise HTTPException(410, "file upload attachment window expired")
    return value


def read_reference(ctx: Context, value: str) -> str:
    if not value.startswith(PREFIX):
        raise HTTPException(503, "legacy file storage is no longer supported")
    service = get_bucket_files(ctx)
    if service is None:
        raise HTTPException(503, "bucket storage is not configured")
    return service.read(value)


def bucket_router(ctx: Context) -> APIRouter:
    router = APIRouter()
    if (ctx.settings.bucket_uploads or ctx.settings.receipt_bucket_uploads) and ctx.settings.store in {
        "memory", "sqlite:", "sqlite::memory:"
    }:
        raise RuntimeError("bucket uploads require a persistent PORTAL_STORE shared by APIs and workers")
    # Initialize at composition time so invalid opt-in configuration fails startup.
    get_bucket_files(ctx)

    def actor(purpose: str, metadata: RecoveryAuthorization, authorization: str | None) -> str:
        if purpose == "recovery":
            uid = ctx.uid(metadata.username)
            if not ctx.limiter.allow(f"recovery:{uid}", ctx.settings.recovery_attempts, ctx.settings.recovery_window):
                raise HTTPException(429, "too many recovery attempts")
            user = ctx.store.get("users", uid)
            if (not user or not ctx.store.get("accounts", uid)
                    or not metadata.student_number_trunc
                    or user["student_number"] != metadata.student_number_trunc
                    or security.read_token(ctx.settings.secret, metadata.challenge, "chal") is None):
                raise HTTPException(400, "recovery upload authorization failed")
            return uid
        account = ctx._account(authorization, None)
        if purpose in ("agm", "cheque") and account["status"] != "verified":
            raise HTTPException(403, "account not verified")
        if purpose == "agm" and not ctx.has_permission(account, PERM_AGM_RSVP):
            raise HTTPException(403, "AGM attendance permission required")
        return account["uuid"]

    def configured() -> BucketFiles:
        service = get_bucket_files(ctx)
        if service is None or not ctx.settings.bucket_uploads:
            raise HTTPException(404, "bucket uploads disabled")
        return service

    @router.get("/api/files/bucket")
    @router.get("/api/auth/files/bucket")
    def configuration(purpose: PURPOSES):
        service = get_bucket_files(ctx)
        return service.configuration() if service else {"enabled": False}

    @router.post("/api/files/bucket")
    @router.post("/api/auth/files/bucket")
    def authorize(data: FileGrantIn, authorization: str | None = Header(None)):
        service = configured()
        uid = actor(data.purpose, data, authorization)
        return service.authorize(data, uid)

    @router.post("/api/files/bucket/{upload_id}/complete")
    @router.post("/api/auth/files/bucket/{upload_id}/complete")
    def complete(upload_id: UUID, metadata: RecoveryAuthorization, authorization: str | None = Header(None)):
        service = configured()
        record = service.store.get(COLLECTION, str(upload_id))
        if not record or record["state"] == "deleted":
            raise HTTPException(404, "unknown file upload")
        if record["purpose"] == "recovery":
            subject = security.read_token(ctx.settings.secret, metadata.completion_token, "bucket-complete")
            if subject != f"{record['uuid']}:{record['id']}":
                raise HTTPException(404, "unknown file upload")
            uid = record["uuid"]
        else:
            uid = actor(record["purpose"], metadata, authorization)
        if record["uuid"] != uid:
            raise HTTPException(404, "unknown file upload")
        result = service.complete(record)
        if result.get("status") == "verifying":
            from fastapi.responses import JSONResponse
            return JSONResponse(result, status_code=202)
        return result

    return router


def bucket_origins(ctx: Context) -> tuple[str, ...]:
    origins: set[str] = set()
    for enabled, endpoint, bucket, region in (
        (ctx.settings.bucket_uploads, ctx.settings.bucket_endpoint,
         ctx.settings.bucket_name, ctx.settings.bucket_region),
        (ctx.settings.receipt_bucket_uploads, ctx.settings.receipt_bucket_endpoint,
         ctx.settings.receipt_bucket, ctx.settings.receipt_bucket_region),
    ):
        if not enabled:
            continue
        if endpoint:
            parsed = urlsplit(endpoint)
            origins.add(f"{parsed.scheme}://{parsed.netloc}")
        elif bucket:
            origins.add(f"https://{bucket}.s3.{region}.amazonaws.com")
            if region == "us-east-1":
                origins.add(f"https://{bucket}.s3.amazonaws.com")
    return tuple(sorted(origins))
