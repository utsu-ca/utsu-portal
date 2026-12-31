"""Finance payout reservations and manual reconciliation.

The export boundary remains closed until the bank format and acceptance are confirmed.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from core.access.permissions import PERM_SAP_FINANCE
from core.contracts import PluginServices
from core.pagination import PageOrder, paginate_page
from core.security import clean_text


class PayoutSelection(BaseModel):
    uid: str = Field(min_length=1, max_length=100)
    revision: int = Field(ge=0)


class PayoutBatchIn(BaseModel):
    items: list[PayoutSelection] = Field(min_length=1, max_length=50)
    effective_date: date


class SubmissionIn(BaseModel):
    revision: int = Field(ge=0)
    submitted_on: date
    reference: str = Field(min_length=1, max_length=200)


class ConfirmIn(BaseModel):
    revision: int = Field(ge=0)
    confirm: bool


class CancelIn(BaseModel):
    confirm: bool


EXPORT_BLOCKED_REASON = "EFT export is blocked pending TD bank channel specification and synthetic file acceptance"
TERMINAL_STATES = frozenset({"paid", "released_for_retry", "cancelled"})


class OutcomeIn(BaseModel):
    revision: int = Field(ge=0)
    outcome: Literal["paid", "unknown", "returned", "rejected"]
    reference: str = Field(min_length=1, max_length=200)


class ResolveItemIn(BaseModel):
    revision: int = Field(ge=0)
    action: Literal["release_for_retry", "cancel_award"]
    reference: str = Field(min_length=1, max_length=200)
    confirm: bool


def _award(submission: dict | None, uid: str, revision: int) -> dict:
    if not submission or submission.get("_rev", 0) != revision:
        raise HTTPException(409, "application changed; select it again")
    review = submission.get("sap_review") or {}
    decision = review.get("decision") or {}
    review_id = review.get("id")
    value = decision.get("amount")
    if (submission.get("status") != "accepted" or decision.get("approved") is not True
            or not isinstance(review_id, str) or not review_id or isinstance(value, bool)):
        raise HTTPException(409, "a current approved award is required")
    raw_cents = decision.get("amount_cents")
    cents: int | None = None
    if "amount_cents" in decision:
        if type(raw_cents) is not int or raw_cents <= 0 or raw_cents > 100_000_000:
            raise HTTPException(409, "award must be a positive exact amount in cents")
        cents = raw_cents
    if value is not None or cents is None:
        try:
            amount = Decimal(str(value))
            if (not amount.is_finite() or amount <= 0 or amount > 1_000_000
                    or amount * 100 != (amount * 100).to_integral_value()):
                raise ValueError
            parsed_cents = int(amount * 100)
        except (InvalidOperation, ValueError):
            raise HTTPException(409, "award must be a positive exact amount in cents") from None
        if cents is not None and parsed_cents != cents:
            raise HTTPException(409, "award amount fields disagree")
        cents = parsed_cents
    award_id = hashlib.sha256(f"{uid}:{review_id}".encode()).hexdigest()
    return {"uid": uid, "award_id": award_id, "review_id": review_id, "amount_cents": cents,
            "application_revision": revision}


def payouts_router(services: PluginServices) -> APIRouter:
    router = APIRouter(prefix="/api/finance/sap/payouts")
    finance = services.auth.require_permission(PERM_SAP_FINANCE)
    store, forms = services.store, services.forms

    def require_atomic() -> None:
        if not forms.supports_atomic_create():
            raise HTTPException(503, "payout reservations require atomic document creation")

    def get_batch(batch_id: str) -> dict:
        batch = store.get("sap_payout_batches", batch_id)
        if not batch:
            raise HTTPException(404, "payout batch not found")
        return batch

    def forbid_self(batch: dict, actor: dict) -> None:
        if any(item["uid"] == actor["uuid"] for item in batch["record"]["items"]):
            raise HTTPException(403, "cannot act on your own payout")

    def validate_item(item: dict, actor: dict) -> None:
        person = services.identity.person(item["uid"])
        if person is None:
            raise HTTPException(503, "recipient identity is unavailable")
        if person.status != "verified":
            raise HTTPException(409, "recipient identity is not verified")
        current = _award(forms.submission("student_aid_bursary", item["uid"]), item["uid"],
                         item["application_revision"])
        if current["award_id"] != item["award_id"] or current["amount_cents"] != item["amount_cents"]:
            raise HTTPException(409, "award changed; prepare a new batch")
        status, revision = services.sap_banking.payout_profile(item["uid"], actor)
        if status != "on_file" or revision != item["bank_revision"]:
            raise HTTPException(409, "banking details changed; prepare a new batch")

    def view(batch: dict, actor: dict) -> dict:
        record = batch["record"]
        today = datetime.fromtimestamp(services.now(), timezone.utc).date()
        unexported = batch["status"] in ("reserving", "ready", "confirmed")
        stale = unexported and date.fromisoformat(record["effective_date"]) < today
        if unexported:
            for item in record["items"]:
                try:
                    validate_item(item, actor)
                except HTTPException as exc:
                    if exc.status_code != 409:
                        raise
                    stale = True
                    break
        items = record["items"]
        return {"id": batch["id"], "status": batch["status"], "stale": stale,
                "revision": batch.get("_rev", 0), "created_at": batch["created_at"],
                "items": items, "item_count": len(items),
                "total_cents": sum(item["amount_cents"] for item in items),
                "paid_count": sum(item["state"] == "paid" for item in items),
                "paid_cents": sum(item["amount_cents"] for item in items if item["state"] == "paid"),
                "unknown_count": sum(item["state"] == "unknown" for item in items),
                "held_count": sum(item["state"] in ("unknown", "returned", "rejected") for item in items),
                "unresolved": sum(item["state"] not in TERMINAL_STATES for item in items),
                "unresolved_cents": sum(item["amount_cents"] for item in items if item["state"] not in TERMINAL_STATES),
                "effective_date": record["effective_date"],
                "export_available": False, "export_blocked_reason": EXPORT_BLOCKED_REASON,
                "submission": record.get("submission")}

    @router.get("/candidates")
    def candidates(cursor: str = Query("", max_length=2048), limit: int = Query(100, ge=1, le=200),
                   actor: dict = finance):
        items = []
        order = (PageOrder("id", str),)
        def approved(submission):
            review = submission.get("sap_review") or {}
            decision = review.get("decision") or {}
            return (submission.get("status") == "accepted" and decision.get("approved") is True
                    and submission.get("uuid") != actor["uuid"])
        submissions, next_cursor = paginate_page(
            lambda after, size: forms.page_submissions("student_aid_bursary", order_by=order,
                                                       after=after, limit=size),
            cursor, limit, order, predicate=approved,
        )
        for submission in submissions:
            uid = submission["uuid"]
            errors = []
            try:
                award = _award(submission, uid, submission.get("_rev", 0))
            except HTTPException as exc:
                errors.append(str(exc.detail))
                award = {"uid": uid, "award_id": None, "amount_cents": None,
                         "application_revision": submission.get("_rev", 0)}
            bank_status, _ = services.sap_banking.payout_profile(uid, actor)
            reservation = store.get("sap_payout_reservations", award["award_id"]) if award["award_id"] else None
            held = bool(reservation and reservation["record"]["state"] != "released")
            prior_attempts = sum(
                entry.get("action") == "reserved"
                for entry in (reservation or {}).get("record", {}).get("history", [])
            )
            person = services.identity.person(uid)
            if person is None:
                raise HTTPException(503, "recipient identity is unavailable")
            if person.status != "verified":
                errors.append("recipient identity is not verified")
            items.append({**award, "name": f"{person.first_name or ''} {person.last_name or ''}".strip() if person else "",
                          "bank_status": bank_status, "reserved": held,
                          "reservation_state": reservation["record"]["state"] if reservation else None,
                          "prior_attempts": prior_attempts, "errors": errors})
        return {"items": items, "next_cursor": next_cursor}

    @router.get("/batches")
    def batches(cursor: str = Query("", max_length=2048), limit: int = Query(50, ge=1, le=100),
                actor: dict = finance):
        order = (PageOrder("created_at", int, descending=True), PageOrder("id", str))
        documents, next_cursor = paginate_page(
            lambda after, size: store.page("sap_payout_batches", order_by=order, after=after, limit=size),
            cursor, limit, order,
        )
        return {"items": [view(document, actor) for document in documents], "next_cursor": next_cursor}

    @router.get("/batches/{batch_id}")
    def batch_detail(batch_id: UUID, actor: dict = finance):
        return view(get_batch(str(batch_id)), actor)

    @router.put("/batches/{batch_id}")
    def prepare(batch_id: UUID, body: PayoutBatchIn, actor: dict = finance):
        require_atomic()
        key = str(batch_id)
        selection = [item.model_dump() for item in body.items]
        if body.effective_date < datetime.fromtimestamp(services.now(), timezone.utc).date():
            raise HTTPException(422, "effective date cannot be in the past")
        if len({item["uid"] for item in selection}) != len(selection) or actor["uuid"] in {i["uid"] for i in selection}:
            raise HTTPException(422, "recipients must be distinct and cannot include yourself")
        batch = store.get("sap_payout_batches", key)
        if batch is None:
            items = []
            for index, selected in enumerate(selection, 1):
                item = _award(forms.submission("student_aid_bursary", selected["uid"]),
                              selected["uid"], selected["revision"])
                status, bank_revision = services.sap_banking.payout_profile(selected["uid"], actor)
                if status != "on_file":
                    raise HTTPException(409, "each recipient must have banking details on file")
                items.append({**item, "bank_revision": bank_revision, "reference": f"{key}-{index}",
                              "state": "reserved", "history": []})
                validate_item(items[-1], actor)
            candidate = {"id": key, "_rev": 1, "created_at": services.now(), "status": "reserving",
                         "record": {"selection": selection, "items": items, "prepared_by": actor["uuid"],
                                    "effective_date": body.effective_date.isoformat()}}
            batch = candidate if store.create("sap_payout_batches", key, candidate) else get_batch(key)
        if (batch["record"]["selection"] != selection
                or batch["record"]["effective_date"] != body.effective_date.isoformat()):
            raise HTTPException(409, "batch identifier is already used for a different selection")
        if batch["status"] not in ("reserving", "ready"):
            raise HTTPException(409, "batch is not available for preparation")
        for item in batch["record"]["items"]:
            if get_batch(key)["status"] not in ("reserving", "ready"):
                raise HTTPException(409, "batch preparation was stopped")
            validate_item(item, actor)
            def reserve(current):
                old = (current or {}).get("record", {})
                if old.get("state") == "reserved" and old.get("batch_id") == key:
                    return None
                if current and old.get("state") == "cancelled":
                    raise HTTPException(409, "award payout was cancelled and cannot be reserved")
                if current and old.get("state") != "released":
                    raise HTTPException(409, "an award is already reserved by another batch")
                history = old.get("history", [])
                attempt = sum(entry.get("action") == "reserved" for entry in history) + 1
                return {"id": item["award_id"], "record": {
                    "batch_id": key, "uid": item["uid"], "state": "reserved",
                    "history": [*history, {"batch_id": key, "at": services.now(),
                                           "action": "reserved", "attempt": attempt}],
                }}
            store.update("sap_payout_reservations", item["award_id"], reserve)
        for item in batch["record"]["items"]:
            validate_item(item, actor)
        def finish(current):
            if not current or current["status"] not in ("reserving", "ready"):
                raise HTTPException(409, "batch preparation was stopped")
            return {**current, "status": "ready"} if current["status"] == "reserving" else None
        batch = store.update("sap_payout_batches", key, finish)
        services.audit.record(actor["uuid"], "sap.payout_prepared", f"sap:payout:{key}", None, None,
                              {"count": len(batch["record"]["items"])})
        return view(batch, actor)

    @router.post("/batches/{batch_id}/cancel")
    def cancel(batch_id: UUID, body: CancelIn, actor: dict = finance):
        if not body.confirm:
            raise HTTPException(422, "explicit cancellation confirmation is required")
        key = str(batch_id)
        def stop(current):
            if not current:
                raise HTTPException(404, "payout batch not found")
            forbid_self(current, actor)
            if current["status"] not in ("reserving", "ready", "confirmed", "cancelled"):
                raise HTTPException(409, "a potentially exposed batch cannot be cancelled automatically")
            return {**current, "status": "cancelled"} if current["status"] != "cancelled" else None
        batch = store.update("sap_payout_batches", key, stop)
        for item in batch["record"]["items"]:
            def release(current):
                record = (current or {}).get("record", {})
                if record.get("batch_id") != key or record.get("state") != "reserved":
                    return None
                return {**current, "record": {**record, "state": "released",
                    "history": [*record.get("history", []),
                                {"batch_id": key, "at": services.now(), "action": "released"}]}}
            store.update("sap_payout_reservations", item["award_id"], release)
        services.audit.record(actor["uuid"], "sap.payout_cancelled", f"sap:payout:{key}")
        return view(batch, actor)

    @router.post("/batches/{batch_id}/confirm")
    def confirm(batch_id: UUID, body: ConfirmIn, actor: dict = finance):
        if not body.confirm:
            raise HTTPException(422, "explicit batch confirmation is required")
        key = str(batch_id)
        batch = get_batch(key)
        forbid_self(batch, actor)
        if batch["status"] != "ready" or batch.get("_rev", 0) != body.revision:
            raise HTTPException(409, "batch changed; review it again")
        if date.fromisoformat(batch["record"]["effective_date"]) < datetime.fromtimestamp(services.now(), timezone.utc).date():
            raise HTTPException(409, "effective date has passed; prepare a new batch")
        for item in batch["record"]["items"]:
            validate_item(item, actor)
            reservation = store.get("sap_payout_reservations", item["award_id"])
            record = (reservation or {}).get("record", {})
            if record.get("state") != "reserved" or record.get("batch_id") != key:
                raise HTTPException(409, "batch reservation is incomplete")
        def finish(current):
            if not current or current["status"] != "ready" or current.get("_rev", 0) != body.revision:
                raise HTTPException(409, "batch changed; review it again")
            return {**current, "status": "confirmed", "record": {**current["record"],
                    "confirmed_by": actor["uuid"], "confirmed_at": services.now()}}
        batch = store.update("sap_payout_batches", key, finish)
        services.audit.record(actor["uuid"], "sap.payout_confirmed", f"sap:payout:{key}")
        return view(batch, actor)

    @router.get("/batches/{batch_id}/export")
    def export(batch_id: UUID, _: dict = finance):
        raise HTTPException(503, EXPORT_BLOCKED_REASON)

    @router.post("/batches/{batch_id}/submission")
    def submission(batch_id: UUID, body: SubmissionIn, actor: dict = finance):
        reference = clean_text(body.reference, 200)
        if not reference or body.submitted_on > datetime.fromtimestamp(services.now(), timezone.utc).date():
            raise HTTPException(422, "a reference and non-future submission date are required")
        key = str(batch_id)
        def submit(current):
            if not current:
                raise HTTPException(404, "payout batch not found")
            forbid_self(current, actor)
            if current["status"] != "exported" or current.get("_rev", 0) != body.revision:
                raise HTTPException(409, "an unchanged exported batch is required")
            event = {"state": "submitted", "reference": reference, "date": body.submitted_on.isoformat(),
                     "by": actor["uuid"], "at": services.now()}
            items = [{**item, "state": "submitted", "history": [*item["history"], event]}
                     for item in current["record"]["items"]]
            return {**current, "status": "submitted", "record": {**current["record"],
                    "submission": event, "items": items}}
        batch = store.update("sap_payout_batches", key, submit)
        services.audit.record(actor["uuid"], "sap.payout_submitted", f"sap:payout:{key}")
        return view(batch, actor)

    @router.post("/batches/{batch_id}/items/{award_id}/outcome")
    def outcome(batch_id: UUID, award_id: str, body: OutcomeIn, actor: dict = finance):
        reference = clean_text(body.reference, 200)
        if not reference:
            raise HTTPException(422, "a bank evidence reference is required")
        key = str(batch_id)
        def reconcile(current):
            if not current:
                raise HTTPException(404, "payout batch not found")
            forbid_self(current, actor)
            if current["status"] != "submitted" or current.get("_rev", 0) != body.revision:
                raise HTTPException(409, "submitted batch changed; reload")
            items = current["record"]["items"]
            found = False
            updated = []
            for item in items:
                if item["award_id"] == award_id:
                    found = True
                    if item["state"] not in ("submitted", "unknown") or item["state"] == body.outcome:
                        raise HTTPException(409, "payment outcome is already final or unchanged")
                    event = {"state": body.outcome, "reference": reference, "by": actor["uuid"], "at": services.now()}
                    item = {**item, "state": body.outcome, "history": [*item["history"], event]}
                updated.append(item)
            if not found:
                raise HTTPException(404, "payment not found in batch")
            if all(i["state"] == "paid" for i in updated):
                next_status = "reconciled"
            elif all(i["state"] in TERMINAL_STATES for i in updated):
                next_status = "closed"
            else:
                next_status = "submitted"
            return {**current, "status": next_status,
                    "record": {**current["record"], "items": updated}}
        batch = store.update("sap_payout_batches", key, reconcile)
        def update_reservation(current):
            record = (current or {}).get("record", {})
            if record.get("batch_id") != key or record.get("state") not in ("reserved", "unknown"):
                return None
            return {**current, "record": {**record, "state": body.outcome,
                "history": [*record.get("history", []),
                            {"batch_id": key, "at": services.now(), "action": body.outcome}]}}
        store.update("sap_payout_reservations", award_id, update_reservation)
        services.audit.record(actor["uuid"], "sap.payout_reconciled", f"sap:payout:{key}", None, None,
                              {"outcome": body.outcome})
        return view(batch, actor)

    @router.post("/batches/{batch_id}/items/{award_id}/resolve")
    def resolve(batch_id: UUID, award_id: str, body: ResolveItemIn, actor: dict = finance):
        if not body.confirm:
            raise HTTPException(422, "explicit resolution confirmation is required")
        reference = clean_text(body.reference, 200)
        if not reference:
            raise HTTPException(422, "a bank evidence reference is required")
        key = str(batch_id)
        item_state = "released_for_retry" if body.action == "release_for_retry" else "cancelled"
        reservation_state = "released" if body.action == "release_for_retry" else "cancelled"
        changed = False

        def resolve_item(current):
            nonlocal changed
            changed = False
            if not current:
                raise HTTPException(404, "payout batch not found")
            forbid_self(current, actor)
            if current["status"] not in ("submitted", "closed"):
                raise HTTPException(409, "only a submitted or closed batch can resolve a held item")
            items = current["record"]["items"]
            found = False
            updated = []
            for item in items:
                if item["award_id"] == award_id:
                    found = True
                    if item["state"] == item_state:
                        return None
                    if current["status"] != "submitted" or current.get("_rev", 0) != body.revision:
                        raise HTTPException(409, "batch changed; reload")
                    if item["state"] not in ("returned", "rejected"):
                        raise HTTPException(409, "only returned or rejected payments can be resolved for retry or cancellation")
                    changed = True
                    event = {"state": item_state, "reference": reference, "by": actor["uuid"], "at": services.now()}
                    item = {**item, "state": item_state, "history": [*item["history"], event]}
                updated.append(item)
            if not found:
                raise HTTPException(404, "payment not found in batch")
            if all(i["state"] == "paid" for i in updated):
                next_status = "reconciled"
            elif all(i["state"] in TERMINAL_STATES for i in updated):
                next_status = "closed"
            else:
                next_status = "submitted"
            return {**current, "status": next_status, "record": {**current["record"], "items": updated}}

        batch = store.update("sap_payout_batches", key, resolve_item)

        def update_reservation(current):
            record = (current or {}).get("record", {})
            if record.get("batch_id") != key or record.get("state") not in ("reserved", "returned", "rejected"):
                return None
            return {**current, "record": {**record, "state": reservation_state,
                "history": [*record.get("history", []),
                            {"batch_id": key, "at": services.now(), "action": reservation_state}]}}

        store.update("sap_payout_reservations", award_id, update_reservation)
        if changed:
            services.audit.record(actor["uuid"], "sap.payout_item_resolved", f"sap:payout:{key}", None, None,
                                  {"action": body.action})
        return view(batch, actor)

    return router
