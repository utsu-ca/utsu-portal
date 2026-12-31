"""Shared financial profile banking, with compatible student aid routes."""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, Field

from ..context import Context
from ..contracts import BankingRoutePolicy
from ..pagination import PageOrder, paginate_store
from ..access.permissions import PERM_PROFILE_FINANCE
from .email import EmailDeliveryUnknown, EmailNotConfigured
from .uploads.bucket_files import accept_reference, get_bucket_files, read_reference

BANKING_FIELDS = ("institution_number", "transit_number", "account_number")
BANKING_ACTIVE = ("on_file", "reverify_requested", "reverify_received")
CHEQUE_DATA_URL = re.compile(r"data:application/pdf;base64,([A-Za-z0-9+/=]+)")


def _ensure_payout_unlocked(current: dict[str, Any] | None) -> None:
    if current and current.get("payout_lock"):
        raise HTTPException(409, "banking details are temporarily locked for payout export")

class BankingIn(BaseModel):
    institution_number: str = Field(pattern=r"^[0-9]{3}$")
    transit_number: str = Field(pattern=r"^[0-9]{5}$")
    account_number: str = Field(pattern=r"^[0-9]{1,12}$")


class DestroyBankingIn(BaseModel):
    confirm: bool


class ReverifyBankingIn(BankingIn):
    token: str = Field(min_length=1, max_length=128)
    void_cheque: str = Field(min_length=1, max_length=6_000_000)


class AcceptBankingIn(BaseModel):
    revision: int = Field(ge=0)
    confirm: bool


def parse_void_cheque(ctx: Context, data_url: str, uid: str) -> dict[str, Any]:
    """Accept an authorized, verified bucket upload as a void cheque."""
    data_url = accept_reference(ctx, data_url, uid, "cheque")
    service = get_bucket_files(ctx)
    if service is None:
        raise HTTPException(503, "encrypted file uploads are not configured")
    record = service.record(data_url)
    return {"data_url": data_url, "sha256": record["sha256"], "size": record["size"],
            "uploaded_at": ctx.now()}


class BankingOperations:
    """
    Banking actions shared by every module that pays people out of `financial_profiles`: reading the details on file,
    asking the holder to re-verify incorrect details by emailing a single-use link, and comparing/accepting the
    replacement. Callers authorise the actor; audit actions are namespaced by `audit_owner`.
    """

    def __init__(self, ctx: Context, *, audit_owner: str = "profile",
                 email_template: str = "financial_banking_reverify") -> None:
        self.ctx, self.audit_owner, self.email_template = ctx, audit_owner, email_template

    def status(self, uid: str) -> str:
        bank = self.ctx.store.get("financial_profiles", uid)
        return bank["status"] if bank else "not_submitted"

    def numbers(self, uid: str, actor: dict, meta: dict | None = None) -> dict:
        ctx = self.ctx
        bank = ctx.store.get("financial_profiles", uid)
        if not bank or bank["status"] not in BANKING_ACTIVE:
            raise HTTPException(404, "banking details unavailable")
        ctx.audit.record(actor["uuid"], f"{self.audit_owner}.banking_accessed", f"user:{uid}", None, None, meta)
        return {field: bank[field] for field in BANKING_FIELDS}

    def destroy(self, uid: str, body: DestroyBankingIn, actor: dict) -> dict:
        ctx = self.ctx
        if not body.confirm:
            raise HTTPException(422, "confirmation required")
        def destroy(current):
            _ensure_payout_unlocked(current)
            if not current or current.get("status") not in BANKING_ACTIVE:
                raise HTTPException(404, "banking details unavailable")
            return {"uuid": uid, "status": "destroyed", "destroyed_at": ctx.now(), "destroyed_by": actor["uuid"]}
        ctx.store.update("financial_profiles", uid, destroy)
        ctx.audit.record(actor["uuid"], f"{self.audit_owner}.banking_destroyed", f"user:{uid}", {"status": "on_file"},
                         {"status": "destroyed"})
        return {"status": "destroyed"}

    def request_reverification(self, uid: str, actor: dict, *, template: str | None = None,
                               params: dict[str, Any] | None = None, meta: dict | None = None) -> dict:
        """One click: the holder is emailed a single-use link to the banking verification page."""
        ctx = self.ctx
        if not ctx.email.is_configured:
            raise HTTPException(503, "email delivery is not configured")
        user = ctx.identity.user(uid)
        account = ctx.identity.account(uid)
        if not user or not account or not account.get("email_verified") or not user.get("email"):
            raise HTTPException(409, "verified applicant email unavailable")
        token = secrets.token_urlsafe(32)
        digest = hmac.new(ctx.settings.secret.encode(), f"sap-banking:{uid}:{token}".encode(), hashlib.sha256).hexdigest()
        expires = ctx.now() + 48 * 3600
        def request(current):
            _ensure_payout_unlocked(current)
            if not current or current.get("status") not in ("on_file", "reverify_requested"):
                raise HTTPException(409, "active banking details without a pending replacement are required")
            return {**current, "status": "reverify_requested", "request_hash": digest, "request_expires": expires}
        ctx.store.update("financial_profiles", uid, request)
        ctx.audit.record(actor["uuid"], f"{self.audit_owner}.banking_reverify_requested", f"user:{uid}", None,
                         {"expires_at": expires}, meta)
        link = f"{ctx.settings.sso_issuer}/static/index.html#sap-banking={token}"
        try:
            ctx.email.send_template(
                user["email"], template or self.email_template,
                {**(params or {}), "link": link}, actor=actor["uuid"]
            )
        except EmailNotConfigured as exc:
            raise HTTPException(503, "email delivery is not configured") from exc
        except EmailDeliveryUnknown as exc:
            raise HTTPException(502, "delivery could not be confirmed; do not retry without checking") from exc
        return {"status": "reverify_requested", "expires_at": expires}

    def compare_pending(self, uid: str, actor: dict, meta: dict | None = None) -> dict:
        ctx = self.ctx
        bank = ctx.store.get("financial_profiles", uid)
        if not bank or bank.get("status") != "reverify_received":
            raise HTTPException(404, "pending banking details unavailable")
        ctx.audit.record(actor["uuid"], f"{self.audit_owner}.banking_pending_accessed", f"user:{uid}", None, None, meta)
        cheque = bank["pending"]["void_cheque"]
        return {"active": {field: bank[field] for field in BANKING_FIELDS},
                "pending": {field: bank["pending"][field] for field in BANKING_FIELDS},
                "void_cheque": {key: cheque[key] for key in ("sha256", "size", "uploaded_at")},
                "revision": bank.get("_rev", 0)}

    def accept(self, uid: str, body: AcceptBankingIn, actor: dict, meta: dict | None = None) -> dict:
        ctx = self.ctx
        if not body.confirm:
            raise HTTPException(422, "confirmation required")
        def accept(current):
            _ensure_payout_unlocked(current)
            if not current or current.get("status") != "reverify_received":
                raise HTTPException(409, "no pending banking details")
            if current.get("_rev", 0) != body.revision:
                raise HTTPException(409, "banking details changed; compare again")
            return {**{k: v for k, v in current.items() if k not in ("pending", "received_at")},
                    **current["pending"], "status": "on_file", "accepted_at": ctx.now(), "accepted_by": actor["uuid"]}
        ctx.store.update("financial_profiles", uid, accept)
        ctx.audit.record(actor["uuid"], f"{self.audit_owner}.banking_reverify_accepted", f"user:{uid}", None, None, meta)
        return {"status": "on_file"}

    def acquire_payout_lock(self, uid: str, batch_id: str, expected_rev: int, actor: dict[str, Any]) -> None:
        ctx = self.ctx

        def lock(current):
            if not current or current.get("status") != "on_file":
                raise HTTPException(409, "banking details unavailable for payout export")
            existing = current.get("payout_lock")
            if existing:
                if existing.get("batch_id") == batch_id:
                    return None
                raise HTTPException(409, "banking details are locked by another payout batch")
            if current.get("_rev", 0) != expected_rev:
                raise HTTPException(409, "banking details changed; prepare a new batch")
            return {**current, "payout_lock": {"batch_id": batch_id, "by": actor["uuid"], "at": ctx.now()}}

        ctx.store.update("financial_profiles", uid, lock)
        ctx.audit.record(actor["uuid"], f"{self.audit_owner}.payout_bank_locked", f"user:{uid}", None, None,
                         {"batch_id": batch_id})

    def release_payout_lock(self, uid: str, batch_id: str, actor: dict[str, Any]) -> None:
        ctx = self.ctx
        released = False

        def unlock(current):
            nonlocal released
            released = False
            existing = (current or {}).get("payout_lock")
            if not current or not existing or existing.get("batch_id") != batch_id:
                return None
            released = True
            return {k: v for k, v in current.items() if k != "payout_lock"}

        ctx.store.update("financial_profiles", uid, unlock)
        if released:
            ctx.audit.record(actor["uuid"], f"{self.audit_owner}.payout_bank_unlocked", f"user:{uid}", None, None,
                             {"batch_id": batch_id})

    def pending_cheque(self, uid: str, actor: dict, meta: dict | None = None) -> Response:
        """The void cheque sent with replacement details, for callers outside the profile file-kind permission."""
        ctx = self.ctx
        bank = ctx.store.get("financial_profiles", uid)
        stored = (bank or {}).get("status") in BANKING_ACTIVE and (
            (bank.get("pending") or {}).get("void_cheque") or bank.get("void_cheque"))
        match = stored and CHEQUE_DATA_URL.fullmatch(read_reference(ctx, stored["data_url"]))
        if not match:
            raise HTTPException(404, "no void cheque on file")
        raw = base64.b64decode(match.group(1), validate=True)
        ctx.audit.record(actor["uuid"], f"{self.audit_owner}.void_cheque_accessed", f"user:{uid}", None,
                         {"sha256": hashlib.sha256(raw).hexdigest()}, meta)
        return pdf_response(raw)


def pdf_response(raw: bytes) -> Response:
    return Response(raw, media_type="application/pdf",
                    headers={"Cache-Control": "no-dbstore", "Content-Disposition": 'inline; filename="void-cheque.pdf"',
                             "X-Content-Type-Options": "nosniff"})


def banking_router(ctx: Context, *, policy: BankingRoutePolicy | None = None,
                   legacy: bool = False) -> APIRouter:
    if legacy:
        if policy is not None:
            raise ValueError("legacy banking routes cannot be combined with a policy")
        # Compatibility for callers of the old shared-router API.
        from sabp.banking import legacy_banking_policy
        policy = legacy_banking_policy(ctx)
    policy = policy or BankingRoutePolicy()
    router = APIRouter(prefix="/api")
    admin = ctx.require_permission(policy.admin_permission)
    mine, staff, finance_path = policy.mine, policy.staff, policy.finance_path
    audit_owner = policy.audit_owner

    @router.put(mine)
    def submit_banking(body: BankingIn, actor: dict = ctx.require_verified()):
        uid = actor["uuid"]
        if policy.validate_submission is not None:
            policy.validate_submission(uid)
        replaced: dict[str, Any] | None = None
        def save(current):
            nonlocal replaced
            _ensure_payout_unlocked(current)
            # Destroyed details leave a tombstone; the holder may submit new details over it. The tombstone itself is
            # overwritten, so what it recorded is carried into the audit entry below.
            if current and current.get("status") != "destroyed":
                raise HTTPException(409, "banking details already submitted")
            replaced = {key: current.get(key) for key in ("status", "destroyed_at", "destroyed_by")} if current else None
            return {"uuid": uid, **body.model_dump(), "status": "on_file", "submitted_at": ctx.now()}
        ctx.store.update("financial_profiles", uid, save)
        if replaced:
            ctx.audit.record(uid, f"{audit_owner}.banking_resubmitted", f"user:{uid}", replaced, {"status": "on_file"},
                             {"replaced_destroyed_at": replaced["destroyed_at"],
                              "replaced_destroyed_by": replaced["destroyed_by"]})
        else:
            ctx.audit.record(uid, f"{audit_owner}.banking_submitted", f"user:{uid}", None, {"status": "on_file"})
        return {"status": "on_file"}

    @router.get(mine)
    def my_banking(actor: dict = ctx.require_verified()):
        bank = ctx.store.get("financial_profiles", actor["uuid"])
        result = {"status": bank["status"] if bank else "not_submitted"}
        if bank and bank["status"] == "reverify_requested":
            result["expires_at"] = bank.get("request_expires")
        return result

    ops = BankingOperations(ctx, audit_owner=audit_owner, email_template=policy.email_template)
    banking_numbers, destroy_details = ops.numbers, ops.destroy
    flag_validation_failed, compare_pending, accept_pending = ops.request_reverification, ops.compare_pending, ops.accept

    def void_cheque_pdf(uid: str, actor: dict) -> Response:
        try:
            raw = ctx.files.read("sap_void_cheque", uid, actor["uuid"], uid)
        except FileNotFoundError as exc:
            raise HTTPException(404, "no void cheque on file") from exc
        except PermissionError as exc:
            raise HTTPException(403, "not permitted to read void cheque") from exc
        return pdf_response(raw)

    @router.get(staff)
    def get_banking(uid: str, actor: dict = admin):
        return banking_numbers(uid, actor)

    @router.delete(staff)
    def destroy_banking(uid: str, body: DestroyBankingIn, actor: dict = admin):
        return destroy_details(uid, body, actor)

    @router.post(staff + "/reverify")
    def request_banking_reverification(uid: str, actor: dict = admin):
        return flag_validation_failed(uid, actor)

    @router.put(mine + "/reverify")
    def reverify_banking(body: ReverifyBankingIn, actor: dict = ctx.require_verified()):
        uid = actor["uuid"]
        cheque = parse_void_cheque(ctx, body.void_cheque, uid)
        digest = hmac.new(ctx.settings.secret.encode(), f"sap-banking:{uid}:{body.token}".encode(), hashlib.sha256).hexdigest()
        pending = {**body.model_dump(exclude={"token", "void_cheque"}), "void_cheque": cheque}
        def receive(current):
            _ensure_payout_unlocked(current)
            if (not current or current.get("status") != "reverify_requested"
                    or current.get("request_expires", 0) <= ctx.now()
                    or not hmac.compare_digest(current.get("request_hash", ""), digest)):
                raise HTTPException(409, "invalid, expired, or already used re-verification link")
            return {**{k: v for k, v in current.items() if k not in ("request_hash", "request_expires")},
                    "status": "reverify_received", "pending": pending, "received_at": ctx.now()}
        ctx.store.update("financial_profiles", uid, receive)
        ctx.audit.record(uid, f"{audit_owner}.banking_reverify_received", f"user:{uid}", None, {"cheque_sha256": cheque["sha256"]})
        return {"status": "reverify_received"}

    @router.get(staff + "/pending")
    def pending_banking(uid: str, actor: dict = admin):
        return compare_pending(uid, actor)

    @router.get(staff + "/cheque")
    def admin_void_cheque(uid: str, actor: dict = admin):
        return void_cheque_pdf(uid, actor)

    @router.post(staff + "/accept")
    def accept_banking(uid: str, body: AcceptBankingIn, actor: dict = admin):
        return accept_pending(uid, body, actor)

    # ---- finance controller portal: banking only, no applications, hardship statements or reviews ----
    finance = ctx.require_permission(policy.finance_permission)

    @router.get(finance_path)
    def finance_banking_list(
        cursor: str = Query("", max_length=2048),
        limit: int = Query(100, ge=1, le=200),
        _: dict = finance,
    ):
        records, next_cursor = paginate_store(
            ctx.store, "financial_profiles", cursor, limit, (PageOrder("uuid", str),)
        )
        items = []
        for bank in records:
            uid = bank["uuid"]
            user = ctx.identity.user(uid) or {}
            items.append({"uuid": uid, "name": f"{user.get('first_name', '')} {user.get('last_name', '')}".strip(),
                          "status": bank["status"], "request_expires": bank.get("request_expires"),
                          "received_at": bank.get("received_at"),
                          "has_cheque": bool(bank.get("void_cheque") or (bank.get("pending") or {}).get("void_cheque")),
                          "approved": None, "awarded_amount": None,
                          **(policy.listing_fields(uid) if policy.listing_fields is not None else {})})
        return {"items": items, "next_cursor": next_cursor}

    if not policy.finance_detail_routes:
        return router

    @router.get(finance_path + "/{uid}")
    def finance_banking_details(uid: str, actor: dict = finance):
        return banking_numbers(uid, actor)

    @router.post(finance_path + "/{uid}/validation-failed")
    def finance_validation_failed(uid: str, actor: dict = finance):
        return flag_validation_failed(uid, actor)

    @router.get(finance_path + "/{uid}/pending")
    def finance_pending(uid: str, actor: dict = finance):
        return compare_pending(uid, actor)

    @router.get(finance_path + "/{uid}/cheque")
    def finance_void_cheque(uid: str, actor: dict = finance):
        return void_cheque_pdf(uid, actor)

    @router.post(finance_path + "/{uid}/accept")
    def finance_accept(uid: str, body: AcceptBankingIn, actor: dict = finance):
        return accept_pending(uid, body, actor)


    return router
