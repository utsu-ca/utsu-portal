"""Identity boundary. The portal never touches accounts/users directly: it asks an `Identity`.

* `LocalIdentity`  – monolith: reads the shared dbstore, signs and verifies tokens itself.
* `RemoteIdentity` – split deployment: verifies Ed25519 tokens offline with the auth service's PUBLIC key (so a
  compromised portal can not mint sessions) and asks the auth service for live account status over a
  service-authenticated internal API."""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from fastapi import HTTPException

from .. import security
from ..contracts import ContactSummary
from ..services.account_check import read_check
from ..services.roster import StoreRoster, match_person

log = logging.getLogger("core.identity")

RECOVERY_SUBJECT = "backup:"


def permits_backup_signin(account: dict) -> bool:
    return (account.get("status") == "verified" and account.get("email_verified") is True
            and not account.get("google_staff_username") and account.get("role") == "applicant"
            and not account.get("roles"))


class Identity:
    def subject(self, raw: str) -> str | None: ...
    def account(self, uuid: str) -> dict | None: ...
    def user(self, uuid: str) -> dict | None: ...
    def resolve(self, username: str) -> dict[str, Any] | None: ...
    def roster_check(self, uuid: str) -> dict | None: ...
    def roster_match(self, person: dict) -> dict | None: ...

    def resolve_student_number(self, student_number: str) -> dict[str, Any] | None: ...

    @staticmethod
    def _contact(resolved: dict[str, Any] | None) -> ContactSummary | None:
        if not resolved or not resolved.get("account"):
            return None
        account: dict[str, Any] = resolved["account"]
        user: dict[str, Any] = resolved.get("user") or {}
        return ContactSummary(resolved["uuid"], account.get("status"), bool(account.get("email_verified")),
                              user.get("email"))

    def resolve_contact(self, username: str) -> ContactSummary | None:
        return self._contact(self.resolve(username))

    def find_contact(self, email: str = "", student_number: str = "") -> ContactSummary | None:
        """The account with this email address or this full student number (exactly one is given)."""
        if bool(email.strip()) == bool(student_number.strip()):
            return None
        if student_number.strip():
            return self._contact(self.resolve_student_number(student_number))
        value = email.strip()
        return self._contact(self.resolve(value)) if "@" in value else None

    def ping(self) -> bool:
        return True

    def authenticate(self, raw: str) -> dict | None:
        sub = self.subject(raw) if raw else None
        if sub and sub.startswith(RECOVERY_SUBJECT):
            uid, _, version = sub.removeprefix(RECOVERY_SUBJECT).partition(":")
            acct = self.account(uid) if version else None
            if acct and acct.get("recovery_version") == version and permits_backup_signin(acct):
                return {**acct, "backup_session": True}
            return None
        acct = self.account(sub) if sub else None
        return acct if acct and acct.get("email_verified") else None


class LocalIdentity(Identity):
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.key = security.load_signing_key(ctx.settings.auth_signing_key, ctx.settings.secret)
        self.pub = [self.key.public_key()]

    def subject(self, raw):
        return security.read_user_token(self.pub, raw)

    def issue(self, uuid: str) -> str:
        return security.sign_user_token(self.key, uuid, self.ctx.settings.token_ttl)

    def issue_backup(self, uuid: str, version: str) -> str:
        return security.sign_user_token(self.key, f"{RECOVERY_SUBJECT}{uuid}:{version}", self.ctx.settings.token_ttl)

    def account(self, uuid):
        return self.ctx.store.get("accounts", uuid)

    def user(self, uuid):
        return self.ctx.store.get("users", uuid)

    def resolve(self, username):
        uid = self.ctx.uid(username)
        a = self.account(uid)
        return {"uuid": uid, "account": a, "user": self.user(uid)} if a else None

    def resolve_student_number(self, student_number):
        digits = re.sub(r"\D", "", student_number)
        if not 7 <= len(digits) <= 10:
            return None
        uid = (self.ctx.store.get("student_ids", security.student_id_uuid(self.ctx.settings.secret, digits)) or {}).get("uuid")
        account = self.account(uid) if uid else None
        return {"uuid": uid, "account": account, "user": self.user(uid)} if account else None

    def roster_check(self, uuid):
        return read_check(self.ctx.store, uuid)

    def roster_match(self, person):
        if not self.ctx.store.get("roster_meta", "current"):
            return None
        match = match_person(person, StoreRoster(self.ctx.store))
        return {"verified": match.verified, "method": match.method, "level": match.level,
                "reason": match.reason, "fuzzy_flag": match.fuzzy_flag}


Fetch = Callable[[str, dict | None], dict | None]


def _is_local_or_cluster_host(host: str) -> bool:
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    for suffix in (".svc", ".svc.cluster.local"):
        if host.endswith(suffix) and len(host) > len(suffix) and not host.startswith("."):
            return True
    return False


def http_fetch(base: str, service_token: str, timeout: float = 3.0) -> Fetch:
    base = base.rstrip("/")
    parsed = urllib.parse.urlsplit(base)
    host = parsed.hostname
    if (
        parsed.scheme not in ("https", "http")
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or (parsed.scheme == "http" and not _is_local_or_cluster_host(host))
    ):
        raise ValueError("PORTAL_AUTH_URL must be https:// (or a cluster-internal .svc address)")

    def fetch(path: str, body: dict | None = None) -> dict | None:
        from ..observability import operation, trace_headers

        with operation("http.client"):
            req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                         headers={"Authorization": "Bearer " + service_token,
                                                  "Content-Type": "application/json", **trace_headers()})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (scheme validated above)
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                raise
    return fetch


class RemoteIdentity(Identity):
    CACHE_TTL = 15  # seconds a status lookup may be reused: bounds how long a revoked account/admin keeps access

    def __init__(self, public_pems: str, fetch: Fetch) -> None:
        self.pub, self.fetch, self._cache = security.load_public_keys(public_pems), fetch, {}

    def subject(self, raw):
        return security.read_user_token(self.pub, raw)

    def _get(self, uuid: str) -> dict | None:
        hit = self._cache.get(uuid)
        if hit and hit[0] > time.time():
            return hit[1]
        try:
            d = self.fetch(f"/internal/accounts/{uuid}", None)
        except Exception:
            log.exception("auth service unreachable")  # fail closed: no identity, no access
            self._cache.pop(uuid, None)
            return None
        if len(self._cache) > 10_000:
            self._cache.clear()
        self._cache[uuid] = (time.time() + self.CACHE_TTL, d)
        return d

    def account(self, uuid):
        d = self._get(uuid)
        return d and d["account"]

    def user(self, uuid):
        d = self._get(uuid)
        return d and d["user"]

    def resolve(self, username):
        try:
            return self.fetch("/internal/resolve", {"username": username})
        except Exception:
            log.exception("auth service unreachable")
            return None

    def resolve_student_number(self, student_number):
        try:
            return self.fetch("/internal/resolve", {"student_number": student_number})
        except Exception:
            log.exception("auth service unreachable")
            return None

    def roster_check(self, uuid):
        try:
            return self.fetch(f"/internal/roster/accounts/{uuid}", None)
        except Exception as exc:
            log.exception("auth service roster check unavailable")
            raise HTTPException(503, "identity roster service unavailable") from exc

    def roster_match(self, person):
        try:
            return self.fetch("/internal/roster/match", person)
        except Exception as exc:
            log.exception("auth service roster match unavailable")
            raise HTTPException(503, "identity roster service unavailable") from exc

    def ping(self):
        try:
            return bool(self.fetch("/internal/ping", None))
        except Exception:
            return False
