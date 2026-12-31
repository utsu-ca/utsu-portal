"""Standalone authentication service: `uvicorn --factory core.authsvc:create_auth_app`.

Owns accounts, users, OTPs, identity verification review and the session-signing key. Runs with its own dbstore,
secret and audit log. The portal talks to it only through (a) Ed25519-signed bearer tokens it can verify offline and
(b) the `/internal` API below, which is gated by a service token and should be reachable only from the portal."""
from __future__ import annotations

import hmac

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

from ..bootstrap import build_app
from ..context import Context
from ..mail.live import Mailer, mailer_from_env
from ..routers.admin import AdminModule
from ..routers.audit import AuditModule
from ..routers.auth import AuthModule
from ..routers.roles import RolesModule
from ..settings import Settings
from ..access.permissions import permission_catalogue_for, role_permissions_for
from ..dbstore import Store
from ..services.account_check import check_account, with_honorary
from ..services.roster import StoreRoster, match_person, roster_session


class Lookup(BaseModel):
    username: str = ""
    student_number: str = ""


class RosterPerson(BaseModel):
    full_name: str
    id: str = ""
    division: str = ""


class InternalModule:
    name = "internal"

    def router(self, ctx: Context) -> APIRouter:
        r = APIRouter(prefix="/internal", include_in_schema=False)
        wants = [t.strip() for t in (ctx.settings.service_token or "").split(",") if t.strip()]  # several tokens = rotation overlap

        def guard(authorization: str | None) -> None:
            got = (authorization or "").removeprefix("Bearer ").strip()
            ok = [hmac.compare_digest(got.encode(), w.encode()) for w in wants]  # no short-circuit: constant work per token
            if not got or not any(ok):
                raise HTTPException(404)  # indistinguishable from a missing route when unauthenticated

        def view(uid: str):
            a, u = ctx.store.get("accounts", uid), ctx.store.get("users", uid)
            if not a or not u:
                return None
            # minimal projection: no hashes, no email/student-id lookup keys
            return {"account": {k: a.get(k) for k in ("uuid", "status", "role", "roles", "email_verified", "recovery_version")},
                    "user": {key: value for key, value in u.items() if key != "username_token"}}

        @r.get("/ping")
        def ping(authorization: str | None = Header(None)):
            guard(authorization)
            return {"ok": True}

        @r.get("/accounts/{uid}")
        def account(uid: str, authorization: str | None = Header(None)):
            guard(authorization)
            d = view(uid)
            if not d:
                raise HTTPException(404)
            return d

        @r.post("/resolve")
        def resolve(b: Lookup, authorization: str | None = Header(None)):
            guard(authorization)
            if b.student_number:
                found = ctx.identity.resolve_student_number(b.student_number)
                if not found:
                    raise HTTPException(404)
                uid = found["uuid"]
            else:
                uid = ctx.uid(b.username)
            d = view(uid)
            if not d:
                raise HTTPException(404)
            return {"uuid": uid, **d}

        @r.get("/roster/accounts/{uid}")
        def roster_account(uid: str, authorization: str | None = Header(None)):
            guard(authorization)
            user = ctx.store.get("users", uid)
            if not user:
                raise HTTPException(404)
            check = None
            if ctx.store.get("roster_meta", "current"):
                digits = (ctx.store.get("roster_identifiers", uid) or {}).get("digits")
                check = {"uuid": uid, **check_account(StoreRoster(ctx.store), user, digits, roster_session(ctx.store))}
            check = with_honorary(ctx.store, uid, check)  # an honorary member needs no roster
            if check is None:
                raise HTTPException(404)
            return check

        @r.post("/roster/match")
        def roster_match(body: RosterPerson, authorization: str | None = Header(None)):
            guard(authorization)
            if not ctx.store.get("roster_meta", "current"):
                raise HTTPException(404)
            match = match_person(body.model_dump(), StoreRoster(ctx.store))
            return {"verified": match.verified, "method": match.method, "level": match.level,
                    "reason": match.reason, "fuzzy_flag": match.fuzzy_flag}

        return r


def create_auth_app(settings: Settings | None = None, store: Store | None = None, mailer: Mailer | None = None):
    from ..observability import setup_observability

    setup_observability("utsu-auth")
    settings = settings or Settings.from_env()
    if settings.service_token is not None and len(settings.service_token) < 32:
        raise RuntimeError("PORTAL_SERVICE_TOKEN must be at least 32 characters")
    if settings.service_token is not None and any(len(t.strip()) < 32 for t in settings.service_token.split(",")):
        raise RuntimeError("PORTAL_SERVICE_TOKEN must be at least 32 characters (comma-separate two while rotating)")
    mods = (AuthModule(), AdminModule(), AuditModule("/api/admin/auth-audit"), RolesModule(), InternalModule())
    from dataclasses import replace
    from ..plugins.host import discover_manifests, select_manifests
    from ..access.role_catalogue import role_catalogue_for
    from ..settings import plugin_settings_for

    settings = replace(settings, audit_db_access=True)  # the identity service records every read/write with its requester
    manifests = select_manifests(discover_manifests(), "local", settings.enabled_plugins)
    return build_app(settings, store, mailer or mailer_from_env(), mods, seed=False, ui=False,
                     role_catalogue=role_catalogue_for(manifests),
                     permission_catalogue=permission_catalogue_for(manifests),
                     role_permissions=role_permissions_for(manifests),
                     plugin_settings=plugin_settings_for(manifests, settings))
