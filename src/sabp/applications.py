"""Student aid application and historical-decision endpoints."""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, time, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, ValidationError

from core.contracts import PluginServices
from core.pagination import PageOrder, paginate_page
from core.access.permissions import PERM_SAP_APPLICATIONS
from core.security import clean_text
from core.services.exports import csv_response
from .historical_import import HistoricalImportError, parse_historical_csv
from .review import application_view
from .terms import normalized_terms

class HistoricalRating(BaseModel):
    reviewer: str = Field(min_length=1, max_length=100)
    level: float = Field(ge=0, le=5, allow_inf_nan=False)
    notes: str = Field(default="", max_length=1000)


class HistoricalPreviewIn(BaseModel):
    csv: str = Field(min_length=1, max_length=1_000_000)


class HistoricalCommitIn(HistoricalPreviewIn):
    line: int = Field(ge=2)
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    candidate_uuid: str = Field(min_length=1, max_length=100)
    revision: int = Field(ge=0)
    confirm: bool


class HistoricalDecision(BaseModel):
    source: str = Field(min_length=1, max_length=200)
    terms: list[str] = Field(min_length=1, max_length=10)
    approved: bool
    amount: float = Field(ge=0, le=1000000, allow_inf_nan=False)
    decided_on: date
    ratings: list[HistoricalRating] = Field(default_factory=list, max_length=20)
    revision: int = Field(ge=0)
    confirm: bool


class StudentAidSubmissionPolicy:
    def save(self, previous: dict | None, candidate: dict) -> dict:
        previous_apps = (previous or {}).get("sap_previous", [])
        completed = list(previous_apps)
        new_application = bool(previous and previous.get("sap_review", {}).get("decision"))
        if new_application:
            completed.append(previous)
        try:
            requested_terms = normalized_terms(candidate["data"])
            overlapping = any(requested_terms.intersection(
                normalized_terms(item.get("data") if isinstance(item, dict) else None))
                for item in completed)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if overlapping:
            raise HTTPException(409, "a completed student aid application already covers a requested term")
        if new_application:
            previous_apps = [*previous_apps, {
                k: value for k, value in previous.items() if k not in ("sap_previous", "_rev")
            }]
        if previous and not new_application and not previous.get("history_only"):
            if previous["status"] in ("accepted", "rejected"):
                raise HTTPException(409, "submission is final")
            if previous.get("sap_review"):
                raise HTTPException(409, "student aid application is under review")
        if new_application:
            candidate = {**candidate, "history": [candidate["history"][-1]]}
        if previous_apps:
            candidate = {**candidate, "sap_previous": previous_apps}
        return candidate

    def validate_status_change(self, current: dict) -> None:
        if current.get("history_only"):
            raise HTTPException(404, "no such submission")
        if current.get("sap_review"):
            raise HTTPException(409, "use the student aid decision workflow for this submission")


def applications_router(services: PluginServices) -> APIRouter:
    router = APIRouter(prefix="/api")
    forms = services.forms
    admin = services.auth.require_permission(PERM_SAP_APPLICATIONS)

    async def preview_input(request: Request) -> HistoricalPreviewIn:
        try:
            return HistoricalPreviewIn.model_validate(await request.json())
        except (json.JSONDecodeError, UnicodeDecodeError, ValidationError) as exc:
            raise HTTPException(422, "invalid historical preview request") from exc

    async def commit_input(request: Request) -> HistoricalCommitIn:
        try:
            return HistoricalCommitIn.model_validate(await request.json())
        except (json.JSONDecodeError, UnicodeDecodeError, ValidationError) as exc:
            raise HTTPException(422, "invalid historical commit request") from exc

    def candidate_for(row, actor):
        errors = list(row["errors"])
        contacts = []
        if not errors:
            for field in ("email", "student_number"):
                if row[field]:
                    contact = services.identity.find_contact(**{field: row[field]})
                    if contact is None:
                        errors.append("identity could not be matched")
                        break
                    contacts.append(contact)
            if not errors and len({contact.uuid for contact in contacts}) != 1:
                errors.append("identity fields match different accounts")
            elif not errors and contacts[0].uuid == actor["uuid"]:
                errors.append("cannot import your own student aid decision")
        return (contacts[0] if contacts and not errors else None), errors

    def source_key(source: str) -> str:
        return hashlib.sha256(clean_text(source, 200).casefold().encode("utf-8")).hexdigest()

    def claim_source(source: str, uid: str, kind: str, digest: str | None = None) -> None:
        if not forms.supports_atomic_create():
            raise HTTPException(503, "historical import requires atomic document creation")
        key = source_key(source)
        expected = {"uid": uid, "kind": kind, "digest": digest}
        existing = services.store.get("sap_history_sources", key)
        if existing is None:
            for submission in forms.submissions("student_aid_bursary"):
                previous = submission.get("sap_previous", [])
                if not isinstance(previous, list):
                    raise HTTPException(409, "historical applications require administrator review")
                for item in previous:
                    if not isinstance(item, dict) or not isinstance(item.get("legacy", {}), dict):
                        raise HTTPException(409, "historical applications require administrator review")
                    old_source = item.get("legacy", {}).get("source")
                    if old_source is not None and not isinstance(old_source, str):
                        raise HTTPException(409, "historical applications require administrator review")
                    if isinstance(old_source, str) and source_key(old_source) == key:
                        raise HTTPException(409, "source reference already imported")
            if services.store.create("sap_history_sources", key, {"id": key, "record": expected}):
                return
            existing = services.store.get("sap_history_sources", key)
        if not existing or existing.get("record") != expected:
            raise HTTPException(409, "source reference is reserved for another import")

    @router.post("/admin/sap/history/preview")
    def preview_history(body: HistoricalPreviewIn = Depends(preview_input), actor: dict = admin):
        today = datetime.fromtimestamp(services.now(), timezone.utc).date()
        try:
            rows = parse_historical_csv(body.csv, today)
        except HistoricalImportError as exc:
            raise HTTPException(422, str(exc)) from exc
        items = []
        for row in rows:
            candidate, errors = candidate_for(row, actor)
            current = forms.stored_submission("student_aid_bursary", candidate.uuid) if candidate else None
            already_imported = False
            retry_pending = False
            has_active_application = bool(current and not current.get("history_only"))
            has_history = bool(current and current.get("sap_previous"))
            if candidate and not errors:
                key = source_key(row["source"])
                expected = {"uid": candidate.uuid, "kind": "bulk", "digest": row["digest"]}
                reserved = services.store.get("sap_history_sources", key)
                previous = (current or {}).get("sap_previous", [])
                malformed = (
                    not isinstance(previous, list)
                    or any(
                        not isinstance(item, dict)
                        or not isinstance(item.get("legacy", {}), dict)
                        or (item.get("legacy", {}).get("source") is not None
                            and not isinstance(item.get("legacy", {}).get("source"), str))
                        for item in previous
                    )
                )
                if malformed:
                    errors.append("historical applications require administrator review")
                elif reserved is not None and reserved.get("record") != expected:
                    errors.append("source reference is reserved for another import")
                else:
                    for item in previous:
                        legacy = item.get("legacy", {})
                        old_source = legacy.get("source", "")
                        if old_source and source_key(old_source) == key:
                            if legacy.get("row_digest") == row["digest"]:
                                already_imported = True
                            else:
                                errors.append("source reference already imported")
                            break
                    if not already_imported and not errors:
                        retry_pending = reserved is not None
                        existing_apps = [*previous, *([current] if has_active_application else [])]
                        try:
                            requested = normalized_terms({"terms": row["terms"]})
                            overlaps = any(requested & normalized_terms(item.get("data")) for item in existing_apps)
                        except ValueError as exc:
                            errors.append(str(exc))
                        else:
                            if overlaps:
                                errors.append("historical terms overlap an existing application")
            status = "already_imported" if already_imported and not errors else ("error" if errors else "ready")
            items.append({
                "line": row["line"], "source": row["source"], "terms": row["terms"],
                "decision": row["decision"], "amount_cents": row["amount_cents"],
                "decided_on": row["decided_on"], "candidate_uuid": candidate.uuid if candidate else None,
                "candidate_email": candidate.email if candidate else None,
                "candidate_status": candidate.status if candidate else None,
                "revision": (current or {}).get("_rev", 0), "digest": row["digest"],
                "historical_payment": bool(row["payment"]), "status": status,
                "already_imported": already_imported, "retry_pending": retry_pending,
                "has_active_application": has_active_application, "has_history": has_history,
                "errors": errors,
            })
        services.audit.record(actor["uuid"], "sap.history_previewed", "sap:history", None, None,
                              {"count": len(items), "invalid": sum(bool(item["errors"]) for item in items)})
        return {"items": items, "import_available": forms.supports_atomic_create()}

    @router.post("/admin/sap/history/commit")
    def commit_history(body: HistoricalCommitIn = Depends(commit_input), actor: dict = admin):
        if not body.confirm:
            raise HTTPException(422, "explicit account confirmation is required")
        today = datetime.fromtimestamp(services.now(), timezone.utc).date()
        try:
            rows = parse_historical_csv(body.csv, today)
        except HistoricalImportError as exc:
            raise HTTPException(422, str(exc)) from exc
        row = next((item for item in rows if item["line"] == body.line), None)
        if not row or row["digest"] != body.digest:
            raise HTTPException(409, "source row changed; preview again")
        candidate, errors = candidate_for(row, actor)
        if errors or not candidate or candidate.uuid != body.candidate_uuid:
            raise HTTPException(409, "identity or source row requires review")
        uid = candidate.uuid
        requested = normalized_terms({"terms": row["terms"]})
        at = int(datetime.combine(date.fromisoformat(row["decided_on"]), time.min, tzinfo=timezone.utc).timestamp())
        now = services.now()
        approved = row["decision"] == "approved"
        status = "accepted" if approved else "rejected"
        snapshot = {
            "version": None, "status": status, "updated_at": at, "data": {"terms": row["terms"]},
            "history": [{"at": at, "status": status, "note": ""}],
            "sap_review": {"decision": {"approved": approved, "amount": row["amount_cents"] / 100,
                                         "amount_cents": row["amount_cents"], "at": at},
                           "reviews": []},
            "legacy": {"source": row["source"], "row_digest": row["digest"], "answers": row["answers"],
                       "imported_by": actor["uuid"], "imported_at": now},
        }
        if row["payment"]:
            snapshot["past_payment"] = {**row["payment"], "recorded_by": actor["uuid"], "recorded_at": now}
        state = {"already": False}

        def save(current):
            previous = (current or {}).get("sap_previous", [])
            if not isinstance(previous, list) or any(not isinstance(item, dict) for item in previous):
                raise HTTPException(409, "historical applications require administrator review")
            for item in previous:
                legacy = item.get("legacy", {})
                if not isinstance(legacy, dict) or not isinstance(legacy.get("source", ""), str):
                    raise HTTPException(409, "historical applications require administrator review")
                if source_key(legacy.get("source", "")) == source_key(row["source"]):
                    if legacy.get("row_digest") == row["digest"]:
                        state["already"] = True
                        return None
                    raise HTTPException(409, "source reference already imported")
            if (current or {}).get("_rev", 0) != body.revision:
                raise HTTPException(409, "application changed; preview again")
            existing_apps = [*previous]
            if current and not current.get("history_only"):
                existing_apps.append(current)
            try:
                overlaps = any(requested & normalized_terms(item.get("data")) for item in existing_apps)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            if overlaps:
                raise HTTPException(409, "historical terms overlap an existing application")
            base = current or {"id": f"student_aid_bursary:{uid}", "form_id": "student_aid_bursary",
                               "uuid": uid, "history_only": True, "history": []}
            return {**base, "sap_previous": [*previous, snapshot]}

        current = forms.stored_submission("student_aid_bursary", uid)
        save(current)
        claim_source(row["source"], uid, "bulk", row["digest"])
        result = forms.update_submission("student_aid_bursary", uid, save)
        if not state["already"]:
            services.audit.record(actor["uuid"], "sap.history_imported", f"user:{uid}", None, None,
                                  {"revision": result["_rev"], "historical_payment": bool(row["payment"])})
        return {"status": "already_imported" if state["already"] else "imported", "revision": result["_rev"]}

    @router.get("/admin/sap/applications")
    def applications(
        cursor: str = Query("", max_length=2048),
        limit: int = Query(100, ge=1, le=200),
        _: dict = admin,
    ):
        order_by = (PageOrder("id", str),)
        submissions, next_cursor = paginate_page(
            lambda after, page_limit: forms.page_submissions(
                "student_aid_bursary", order_by=order_by, after=after, limit=page_limit
            ),
            cursor,
            limit,
            order_by,
        )
        items = [application_view(services, submission) for submission in submissions]
        return {"items": items, "next_cursor": next_cursor}

    @router.get("/admin/sap/applications.csv")
    def export_applications(actor: dict = admin):
        rows = []
        submissions = sorted(forms.submissions("student_aid_bursary"), key=lambda s: s["id"])
        for submission in submissions:
            item = application_view(services, submission)
            terms = item["data"].get("terms") or []
            if not isinstance(terms, list) or any(not isinstance(term, str) for term in terms):
                raise HTTPException(409, "application terms require administrator review before export")
            decision = (submission.get("sap_review") or {}).get("decision") or {}
            rows.append({"id": item["id"], "uuid": item["uuid"], "name": item["name"],
                         "terms": "; ".join(terms), "bursary_type": item["data"].get("bursary_type", ""),
                         "amount_requested": item["data"].get("amount_requested", ""),
                         "submission_status": item["submission_status"], "eligible": item["eligible"],
                         "roster_reason": item["roster_reason"], "review_stage": item["review_stage"],
                         "wfni": item["wfni"].get("score"), "wfni_status": item["wfni"]["status"],
                         "approved": decision.get("approved"), "awarded_amount": decision.get("amount")})
        services.audit.record(actor["uuid"], "sap.applications_exported", "sap:applications", None, None,
                              {"count": len(rows)})
        return csv_response("sap-applications.csv",
                            ["id", "uuid", "name", "terms", "bursary_type", "amount_requested",
                             "submission_status", "eligible", "roster_reason", "review_stage",
                             "wfni", "wfni_status", "approved", "awarded_amount"], rows)

    @router.get("/me/sap")
    def my_application(account: dict = services.auth.require_verified()):
        submission = forms.submission("student_aid_bursary", account["uuid"])
        return application_view(services, submission) if submission else None

    @router.get("/me/sap/history")
    def my_history(account: dict = services.auth.require_verified()):
        submission = forms.stored_submission("student_aid_bursary", account["uuid"])
        return [{k: item[k] for k in ("version", "status", "updated_at", "data", "history")}
                | {"decision": {k: item["sap_review"]["decision"][k] for k in ("approved", "amount", "at")}}
                for item in (submission or {}).get("sap_previous", [])]

    @router.get("/admin/sap/applications/{uid}/history")
    def application_history(uid: str, _: dict = admin):
        submission = forms.stored_submission("student_aid_bursary", uid)
        if not submission:
            raise HTTPException(404, "application not found")
        return submission.get("sap_previous", [])

    @router.post("/admin/sap/applications/{uid}/history")
    def import_history(uid: str, body: HistoricalDecision, actor: dict = admin):
        if uid == actor["uuid"]:
            raise HTTPException(403, "cannot import your own student aid decision")
        source = clean_text(body.source, 200).strip()
        if not body.confirm or not source or (not body.approved and body.amount != 0):
            raise HTTPException(422, "confirmation, a source reference and a valid decision amount are required")
        if body.decided_on > datetime.fromtimestamp(services.now(), timezone.utc).date():
            raise HTTPException(422, "decision date cannot be in the future")
        if any(len(term) > 100 for term in body.terms):
            raise HTTPException(422, "historical terms must be at most 100 characters")
        try:
            terms = [clean_text(term, 100).strip() for term in body.terms]
            requested = normalized_terms({"terms": terms})
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if len(requested) != len(terms):
            raise HTTPException(422, "duplicate terms are not allowed")
        ratings = []
        for rating in body.ratings:
            reviewer = clean_text(rating.reviewer, 100).strip()
            if not reviewer:
                raise HTTPException(422, "reviewer name cannot be blank")
            ratings.append({"reviewer": reviewer, "level": rating.level,
                            "notes": clean_text(rating.notes, 1000, multiline=True)})
        at = int(datetime.combine(body.decided_on, time.min, tzinfo=timezone.utc).timestamp())
        now = services.now()
        status = "accepted" if body.approved else "rejected"
        snapshot = {"version": None, "status": status, "updated_at": at, "data": {"terms": terms},
                    "history": [{"at": at, "status": status, "note": ""}],
                    "sap_review": {"decision": {"approved": body.approved, "amount": body.amount, "at": at},
                                   "reviews": ratings},
                    "legacy": {"source": source, "imported_by": actor["uuid"], "imported_at": now}}

        def save(current):
            if not current:
                raise HTTPException(404, "an existing portal application is required")
            if current.get("_rev", 0) != body.revision:
                raise HTTPException(409, "application changed; reload before importing")
            previous = current.get("sap_previous", [])
            if not isinstance(previous, list):
                raise HTTPException(409, "historical applications require administrator review")
            for item in previous:
                if not isinstance(item, dict):
                    raise HTTPException(409, "historical applications require administrator review")
                legacy = item.get("legacy", {})
                if not isinstance(legacy, dict) or not isinstance(legacy.get("source", ""), str):
                    raise HTTPException(409, "historical applications require administrator review")
                if legacy.get("source", "").casefold() == source.casefold():
                    raise HTTPException(409, "source reference already imported for this account")
            try:
                active = [] if current.get("history_only") else [current]
                overlaps = any(requested & normalized_terms(item.get("data")) for item in [*previous, *active])
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            if overlaps:
                raise HTTPException(409, "historical terms overlap an existing application")
            return {**current, "sap_previous": [*previous, snapshot]}

        save(forms.stored_submission("student_aid_bursary", uid))
        claim_source(source, uid, "manual")
        result = forms.update_submission("student_aid_bursary", uid, save)
        services.audit.record(actor["uuid"], "sap.history_imported", f"user:{uid}", None, None,
                              {"source": source, "terms": terms, "revision": result["_rev"]})
        return {"status": "imported", "revision": result["_rev"]}


    return router
