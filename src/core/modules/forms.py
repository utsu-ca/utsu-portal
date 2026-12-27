"""Form templates (admin), published static forms (public) and submissions with status pages."""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .. import formdef
from ..context import Context
from ..pagination import PageOrder, paginate_page
from ..access.permissions import PERM_FORMS_MANAGE
from ..services.submissions import get_submission_policy, validate_submission_eligibility

name = "forms"
STATUSES = ("submitted", "under_review", "needs_info", "accepted", "rejected")
FINAL_STATUSES = ("accepted", "rejected")


class DraftIn(BaseModel):
    yaml: str | None = None
    schema_: dict | None = Field(None, alias="schema")
    base_rev: int | None = None

    model_config = {"populate_by_name": True}


class SubmitIn(BaseModel):
    version: int
    hash: str
    data: dict


class StatusIn(BaseModel):
    status: str
    note: str = ""


class ReopenIn(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class FormsModule:
    name = name

    def router(self, ctx: Context) -> APIRouter:
        r = APIRouter(prefix="/api")
        S = ctx.store
        forms = ctx.forms.core_view()
        admin = ctx.require_permission(PERM_FORMS_MANAGE)
        verified = ctx.require_verified()

        def published(fid: str) -> dict:
            if ctx.form_registry.owner(fid) is None:
                raise HTTPException(404, "form not found")
            f = S.get("forms", fid)
            if not f or not f.get("published_version"):
                raise HTTPException(404, "form not published")
            return S.get("form_versions", f"{fid}@{f['published_version']}")

        # ---------- public / applicant ----------
        @r.get("/forms")
        def list_forms():
            out = []
            for fid in ctx.form_registry.form_ids():
                f = S.get("forms", fid)
                if not f:
                    continue
                if f.get("published_version"):
                    v = S.get("form_versions", f"{f['id']}@{f['published_version']}")
                    out.append({"id": f["id"], "title": v["schema"]["title"], "version": v["version"], "hash": v["hash"]})
            return sorted(out, key=lambda x: x["id"])

        @r.get("/forms/{fid}/static")
        def static_form(fid: str, response: Response, request: Request):
            v = published(fid)
            etag = f'"{v["hash"]}"'
            if request.headers.get("if-none-match") == etag:
                return Response(status_code=304, headers={"ETag": etag})
            response.headers["ETag"] = etag
            response.headers["Cache-Control"] = "public, max-age=60"
            return {"schema": v["schema"], "version": v["version"], "hash": v["hash"], "yaml": v["yaml"]}

        @r.put("/forms/{fid}/submission")
        def submit(fid: str, b: SubmitIn, acct: dict = verified):
            v = published(fid)
            policy = get_submission_policy(ctx, fid)
            membership = validate_submission_eligibility(ctx, policy, acct)
            if (b.version, b.hash) != (v["version"], v["hash"]):
                raise HTTPException(409, {"error": "form changed; reload", "version": v["version"], "hash": v["hash"]})
            try:
                data = formdef.validate_submission(v["schema"], b.data)
            except formdef.FormError as e:
                raise HTTPException(422, e.errors)
            key = f"{fid}:{acct['uuid']}"
            seen = {}

            def save(prev):
                history = (prev or {}).get("history", []) + [
                    {"at": ctx.now(), "status": "submitted", "note": ""}]
                candidate = {
                    "id": key, "form_id": fid, "uuid": acct["uuid"], "version": v["version"], "hash": v["hash"],
                    "data": data, "status": "submitted", "updated_at": ctx.now(), "history": history,
                }
                if membership:
                    candidate["membership"] = membership
                if policy is not None and policy.save is not None:
                    result = policy.save(prev, candidate)
                else:
                    if prev and prev.get("status") in FINAL_STATUSES:
                        raise HTTPException(409, "submission is final")
                    result = candidate
                seen["prev"] = prev
                return result

            doc = forms.update_submission(fid, acct["uuid"], save)
            prev, hist = seen["prev"], doc["history"]
            ctx.audit.record(acct["uuid"], "submission.saved", f"form:{fid}", (prev or {}).get("data"), data, {"version": v["version"], "revision": len(hist)})
            return {"status": "submitted"}

        @r.get("/me/submissions")
        def my_submissions(acct: dict = ctx.require_user()):
            return [{k: s[k] for k in ("form_id", "version", "status", "updated_at", "history", "data")}
                    | {"note": s["history"][-1].get("note", "")}
                    for fid in ctx.form_registry.form_ids()
                    for s in forms.submissions(fid, uuid=acct["uuid"])]

        # ---------- admin: templates ----------
        def _ensure(fid: str) -> dict:
            if ctx.form_registry.owner(fid) is None:
                raise HTTPException(404, "unknown form")
            f = S.get("forms", fid)
            if not f:
                raise HTTPException(404, "unknown form")
            return f

        @r.get("/admin/forms")
        def admin_list(_: dict = admin):
            return [{"id": f["id"], "rev": f["rev"], "published_version": f.get("published_version")}
                    for fid in ctx.form_registry.form_ids() if (f := S.get("forms", fid))]

        @r.get("/admin/forms/{fid}")
        def admin_get(fid: str, _: dict = admin):
            f = _ensure(fid)
            versions = sorted(v["version"] for v in S.list("form_versions", id=fid))
            return {**f, "versions": versions}

        @r.post("/admin/forms/convert")
        def convert(b: DraftIn, _: dict = admin):
            """YAML<->schema conversion for the WYSIWYG builder."""
            try:
                if b.yaml is not None:
                    return {"schema": formdef.parse_yaml(b.yaml)}
                return {"yaml": formdef.to_yaml(formdef.validate_schema(b.schema_))}
            except formdef.FormError as e:
                raise HTTPException(422, e.errors)

        @r.put("/admin/forms/{fid}/draft")
        def save_draft(fid: str, b: DraftIn, a: dict = admin):
            _ensure(fid)
            try:
                schema = formdef.parse_yaml(b.yaml) if b.yaml is not None else formdef.validate_schema(b.schema_)
            except formdef.FormError as e:
                raise HTTPException(422, e.errors)
            if schema["id"] != fid:
                raise HTTPException(422, "id in the definition must match the URL")
            h = formdef.schema_hash(schema)
            existing = S.get("form_versions", f"{fid}@{schema['version']}")
            if existing and existing["hash"] != h:
                raise HTTPException(409, f"version {schema['version']} is already published with a different definition; bump the version")
            seen = {}

            def save(f):  # optimistic lock on the document plus the editor's base_rev: concurrent admin edits never overwrite silently
                f = f or {"id": fid, "rev": 0, "published_version": None}
                if b.base_rev is not None and b.base_rev != f["rev"]:
                    raise HTTPException(409, {"error": "draft changed by someone else", "rev": f["rev"], "yaml": f.get("draft_yaml")})
                seen["old"] = f.get("draft_yaml")
                return {**f, "rev": f["rev"] + 1, "draft_yaml": formdef.to_yaml(schema), "draft_hash": h,
                        "draft_version": schema["version"], "updated_by": a["uuid"]}

            f, old = S.update("forms", fid, save), seen["old"]
            ctx.audit.record(a["uuid"], "form.draft_saved", f"form:{fid}", {"yaml": old}, {"yaml": f["draft_yaml"]}, {"rev": f["rev"], "version": schema["version"]})
            ctx.bus.publish(f"form:{fid}", {"rev": f["rev"], "yaml": f["draft_yaml"], "by": a["uuid"]})
            return {"rev": f["rev"], "hash": h, "version": schema["version"]}

        @r.post("/admin/forms/{fid}/publish")
        def publish(fid: str, a: dict = admin):
            f = _ensure(fid)
            schema = formdef.parse_yaml(f["draft_yaml"])
            h = formdef.schema_hash(schema)
            key = f"{fid}@{schema['version']}"
            ex = S.get("form_versions", key)
            if ex and ex["hash"] != h:
                raise HTTPException(409, "this version was published with a different definition; bump the version")
            cur = f.get("published_version")
            if cur and schema["version"] < cur:
                raise HTTPException(409, "version is older than the currently published one")
            if not ex:
                S.put("form_versions", key, {"id": fid, "version": schema["version"], "hash": h, "schema": schema,
                                             "yaml": f["draft_yaml"], "published_at": ctx.now(), "by": a["uuid"]})
            prev = {}

            def setpub(cur):
                prev["v"] = cur.get("published_version")
                return {**cur, "published_version": schema["version"]}

            f = S.update("forms", fid, setpub)
            prev_pub = prev["v"]
            ctx.audit.record(a["uuid"], "form.published", f"form:{fid}", {"published_version": prev_pub},
                             {"published_version": f["published_version"], "yaml": f["draft_yaml"]}, {"hash": h})
            ctx.bus.publish(f"form:{fid}", {"rev": f["rev"], "published_version": f["published_version"]})
            return {"published_version": f["published_version"], "hash": h}

        @r.post("/admin/forms/{fid}/unpublish")
        def unpublish(fid: str, a: dict = admin):
            f = _ensure(fid)
            prev = {}

            def clear(cur):
                prev["v"] = cur.get("published_version")
                return {**cur, "published_version": None}

            f = S.update("forms", fid, clear)
            prev_pub = prev["v"]
            ctx.audit.record(a["uuid"], "form.unpublished", f"form:{fid}", {"published_version": prev_pub}, {"published_version": None})
            ctx.bus.publish(f"form:{fid}", {"rev": f["rev"], "published_version": None})
            return {"published_version": None}

        @r.get("/admin/forms/{fid}/events")
        async def events(fid: str, request: Request, _: dict = admin):
            _ensure(fid)

            async def gen():
                yield ": connected\n\n"
                async for ev in ctx.bus.listen(f"form:{fid}", request.is_disconnected):
                    yield ": keepalive\n\n" if ev is None else f"data: {json.dumps(ev)}\n\n"

            return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-dbstore"})

        # ---------- admin: submissions ----------
        @r.get("/admin/forms/{fid}/submissions")
        def admin_submissions(
            fid: str,
            cursor: str = Query("", max_length=2048),
            limit: int = Query(100, ge=1, le=200),
            _: dict = admin,
        ):
            _ensure(fid)
            order_by = (PageOrder("id", str),)
            page, next_cursor = paginate_page(
                lambda after, page_limit: forms.page_submissions(
                    fid, order_by=order_by, after=after, limit=page_limit
                ),
                cursor,
                limit,
                order_by,
            )
            out = []
            for s in page:
                u = ctx.identity.user(s["uuid"]) or {}
                out.append({k: s[k] for k in ("id", "form_id", "uuid", "version", "hash", "data", "status", "updated_at", "history")}
                           | {"applicant": {k: u.get(k) for k in ("preferred_name", "first_name", "last_name", "email", "student_number")}})
            return {"items": out, "next_cursor": next_cursor}

        @r.post("/admin/submissions/{fid}/{uid}/status")
        def set_status(fid: str, uid: str, b: StatusIn, a: dict = admin):
            _ensure(fid)
            if b.status not in STATUSES:
                raise HTTPException(422, f"status must be one of {STATUSES}")
            policy = get_submission_policy(ctx, fid)
            seen = {}

            def setstatus(s):
                if not s:
                    raise HTTPException(404, "no such submission")
                if policy is not None and policy.validate_status_change is not None:
                    policy.validate_status_change(s)
                if s["status"] in FINAL_STATUSES:
                    raise HTTPException(409, "submission is final; reopen it before changing its status")
                seen["old"] = s["status"]
                s["history"].append({"at": ctx.now(), "status": b.status, "note": b.note[:500]})
                return {**s, "status": b.status, "updated_at": ctx.now()}

            forms.update_submission(fid, uid, setstatus)
            old_status = seen["old"]
            ctx.audit.record(a["uuid"], "submission.status", f"form:{fid}", {"status": old_status}, {"status": b.status}, {"applicant": uid, "note": b.note[:200]})
            return {"status": b.status}

        @r.post("/admin/submissions/{fid}/{uid}/reopen")
        def reopen(fid: str, uid: str, b: ReopenIn, a: dict = admin):
            _ensure(fid)
            reason = b.reason.strip()
            if not reason:
                raise HTTPException(422, "a reason is required to reopen a submission")
            policy = get_submission_policy(ctx, fid)
            seen = {}

            def change(s):
                if not s:
                    raise HTTPException(404, "no such submission")
                if policy is not None and policy.validate_status_change is not None:
                    policy.validate_status_change(s)
                if s["status"] not in FINAL_STATUSES:
                    raise HTTPException(409, "only a final submission can be reopened")
                seen["old"] = s["status"]
                now = ctx.now()
                return {**s, "status": "under_review", "updated_at": now,
                        "history": [*s["history"], {"at": now, "status": "under_review",
                                                    "note": reason, "by": a["uuid"]}]}

            forms.update_submission(fid, uid, change)
            ctx.audit.record(a["uuid"], "submission.reopened", f"form:{fid}", {"status": seen["old"]},
                             {"status": "under_review"}, {"applicant": uid, "reason": reason[:200]})
            return {"status": "under_review"}

        return r
