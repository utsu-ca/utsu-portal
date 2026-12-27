import base64
import csv
import hashlib
import io
import json
import os
import sys
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(__file__))
from test_portal import IMG, _upload_test_file, activate, login, register, scan  # noqa: E402
from core import create_app  # noqa: E402
from core.mail.live import OutboxMailer  # noqa: E402
from core.settings import Settings  # noqa: E402

REDIR = "https://zoom.example/sso/cb"


def test_agm_client_registration_does_not_depend_on_router_order():
    from core.bootstrap import build_app
    from core.access.permissions import permission_catalogue_for, role_permissions_for
    from core.plugins.host import load_modules
    from core.access.role_catalogue import role_catalogue_for
    from core.settings import plugin_settings_for

    settings = Settings(
        secret="s" * 32,
        enabled_plugins=("agm",),
        zoom_client_secret="zsecret",
        zoom_redirect_uris=(REDIR,),
    )
    manifests, modules = load_modules("local", settings.enabled_plugins)
    selected_modules = tuple(module for module in modules if module.name in {"agm", "sso"})
    app = build_app(
        settings,
        None,
        OutboxMailer(),
        tuple(reversed(selected_modules)),
        seed=False,
        ui=False,
        form_owners={form_id: manifest.id for manifest in manifests for form_id in manifest.form_ids},
        role_catalogue=role_catalogue_for(manifests),
        permission_catalogue=permission_catalogue_for(manifests),
        role_permissions=role_permissions_for(manifests),
        plugin_settings=plugin_settings_for(manifests, settings),
    )
    client = app.state.ctx.services["sso"].clients["zoom"]
    assert client.redirect_uris == (REDIR,)
    assert client.eligibility({"uuid": "not-rostered"}, {}) == "not on the student roster"
    assert "zoom_client_secret" not in app.state.ctx.plugin_settings["agm"]


@pytest.fixture
def env():
    mail = OutboxMailer()
    c = TestClient(create_app(Settings(secret="s" * 32, admin_emails=("boss@x.ca",), zoom_client_secret="zsecret", zoom_redirect_uris=(REDIR,),
                                       zoom_url="https://zoom.example/j/1", zoom_sso_url="https://zoom.example/sso",
                                       agm_verify_mode="auto"), mailer=mail))
    register(c, mail, "boss", "boss@x.ca", sn="9999999999", first="Bo", last="Ss")
    h = {"boss": login(c, mail, "boss")}
    for u, sn in (("ada", "1234567890"), ("bob", "2234567890")):
        register(c, mail, u, f"{u}@x.ca", sn=sn, first=u.title(), last="Test")
        h[u] = login(c, mail, u)
        r = c.post("/api/verification", json={**scan(c, h[u]), "first_name": u.title(), "last_name": "Test"}, headers=h[u])
        c.post(f"/api/admin/verifications/{r.json()['id']}/decision", json={"approve": True}, headers=h["boss"])
    roster = "First Name,Last Name,Truncated Student Number,Faculty,Division\nAda,Test,xxxxx6789x,ARTSC,UC\nBob,Test,xxxxx6789x,ARTSC,UC\n"
    assert c.post("/api/admin/roster", json={"csv": roster}, headers=h["boss"]).json()["rostered"] == 2
    return c, h


def test_unrostered_account_cannot_reach_the_agm(env):
    c, h = env
    c.post("/api/admin/roster", json={"csv": "First Name,Last Name,Truncated Student Number,Faculty,Division\nAda,Test,xxxxx6789x,ARTSC,UC\n"}, headers=h["boss"])
    assert c.get("/api/agm/invitation", headers=h["ada"]).status_code == 200
    assert c.get("/api/agm/invitation", headers=h["bob"]).status_code == 403


def test_roster_removal_blocks_checkin_and_zoom_sso(env):
    c, h = env
    rsvp(c, h, "bob", "Online")
    bob = uid(c, h, "bob")
    cid = submit_check(c, h, "bob")["id"]
    assert c.post(f"/api/admin/agm/verifications/{cid}/decision", json={"approve": True}, headers=h["boss"]).status_code == 200
    roster = "First Name,Last Name,Truncated Student Number,Faculty,Division\nAda,Test,xxxxx6789x,ARTSC,UC\n"
    assert c.post("/api/admin/roster", json={"csv": roster}, headers=h["boss"]).status_code == 200
    rsvps = c.get("/api/admin/agm/rsvps", headers=h["boss"]).json()["items"]
    assert [(r["name"], r["eligible"]) for r in rsvps if r["name"] == "Bob Test"] == [("Bob Test", False)]
    assert c.get("/api/admin/agm/alerts", headers=h["boss"]).status_code == 404
    assert c.post("/api/admin/agm/checkin", json={"uuid": bob}, headers=h["boss"]).status_code == 403
    assert c.app.state.ctx.store.get("agm_attendance", bob) is None
    body = {"client_id": "zoom", "redirect_uri": REDIR}
    assert c.post("/api/sso/authorize", json=body, headers=h["bob"]).status_code == 403


def test_admin_registration_report_and_standalone_verification(env):
    c, h = env
    rsvp(c, h, "ada", "In person", accessibility="=Needs a quiet space", proxy=True, proxy_name="Proxy Person")
    rsvp(c, h, "bob", "Online")
    assert c.get("/api/admin/agm/rsvps", headers=h["ada"]).status_code == 403
    assert c.get("/api/admin/agm/rsvps.csv", headers=h["ada"]).status_code == 403
    export = c.get("/api/admin/agm/rsvps.csv", headers=h["boss"])
    rows = list(csv.DictReader(io.StringIO(export.content.decode("utf-8-sig"))))
    assert {row["name"] for row in rows} == {"Ada Test", "Bob Test"}
    ada = next(row for row in rows if row["name"] == "Ada Test")
    assert ada["accessibility"] == "'=Needs a quiet space" and ada["proxy_name"] == "Proxy Person"
    assert export.headers["cache-control"] == "no-dbstore"
    assert "agm.rsvps_exported" in {e["action"] for e in c.get("/api/admin/audit?limit=200", headers=h["boss"]).json()["entries"]}
    assert c.get("/api/agm/invitation", headers=h["bob"]).json()["id_verified"] is False  # applicant is told what is left
    cid = submit_check(c, h, "bob")["id"]
    assert c.post(f"/api/admin/agm/verifications/{cid}/decision", json={"approve": True}, headers=h["boss"]).status_code == 200
    assert c.get("/api/agm/invitation", headers=h["bob"]).json()["id_verified"] is True
    first = c.get("/api/admin/agm/rsvps?limit=1", headers=h["boss"]).json()
    assert len(first["items"]) == 1 and first["items"][0]["eligible"]
    second = c.get("/api/admin/agm/rsvps", params={"cursor": first["next_cursor"], "limit": 1},
                   headers=h["boss"]).json()
    assert len(second["items"]) == 1 and second["next_cursor"] is None
    assert first["items"][0]["uuid"] != second["items"][0]["uuid"]
    assert c.get("/api/admin/agm/rsvps?limit=201", headers=h["boss"]).status_code == 422
    assert c.get("/api/admin/agm/rsvps?cursor=%21", headers=h["boss"]).status_code == 422
    ada_entry = next(item for item in first["items"] + second["items"] if item["name"] == "Ada Test")
    assert ada_entry["accessibility"] == "=Needs a quiet space" and ada_entry["proxy_name"] == "Proxy Person"
    assert c.get("/api/admin/agm/rsvps?limit=0", headers=h["boss"]).status_code == 422
    match = c.post("/api/admin/agm/verify", json={"full_name": "Ada Test", "student_number": "6789"},
                   headers=h["boss"])
    assert match.status_code == 200 and match.json()["verified"]
    assert c.post("/api/admin/agm/verify", json={"full_name": "Unknown Person"}, headers=h["ada"]).status_code == 403


def rsvp(c, h, who, mode, **extra):
    f = c.get("/api/forms/agm_rsvp/static").json()
    data = {"attendance": mode, "division": "UTSG", "eligible": True, **extra}
    r = c.put("/api/forms/agm_rsvp/submission", json={"version": f["version"], "hash": f["hash"], "data": data}, headers=h[who])
    assert r.status_code == 200, r.text


def uid(c, h, who):
    return c.get("/api/me", headers=h[who]).json()["user"]["uuid"]


def submit_check(c, h, who):
    chal = c.get("/api/agm/verify/challenge", headers=h[who]).json()["challenge"]
    face = _upload_test_file(c, h[who], "agm")
    card = _upload_test_file(c, h[who], "agm")
    response = c.post("/api/agm/verify", json={"face": face, "id_card": card, "challenge": chal}, headers=h[who])
    assert response.status_code == 201, response.text
    return response.json()


def test_agm_bucket_references_are_validated_and_read_after_authorization(env, monkeypatch):
    c, h = env
    ctx = c.app.state.ctx
    rsvp(c, h, "ada", "Online")
    account_id = uid(c, h, "ada")
    face = "bucket:v1:00000000-0000-4000-8000-000000000001:10"
    card = "bucket:v1:00000000-0000-4000-8000-000000000002:11"
    calls, reads = [], []

    def prepare(purpose, value, actor):
        calls.append((purpose, value, actor))
        return value

    def resolve(value):
        reads.append(value)
        return {face: IMG, card: IMG}.get(value, value)

    monkeypatch.setattr(ctx.files, "_prepare_upload", prepare)
    monkeypatch.setattr(ctx.files, "_resolve_upload", resolve)
    challenge = c.get("/api/agm/verify/challenge", headers=h["ada"]).json()["challenge"]
    response = c.post("/api/agm/verify", json={"face": face, "id_card": card, "challenge": challenge}, headers=h["ada"])
    assert response.status_code == 201, response.text
    assert calls == [("agm", face, account_id), ("agm", card, account_id)]
    check_id = response.json()["id"]
    stored = ctx.store.get("agm_media", check_id)
    assert (stored["face"], stored["id_card"]) == (face, card)
    url = f"/api/admin/agm/verifications/{check_id}/media"
    assert c.get(url, headers=h["ada"]).status_code == 403
    assert reads == []
    assert c.get(url, headers=h["boss"]).json() == {"face": IMG, "id_card": IMG}
    assert reads == [face, card]


def test_agm_rejects_unaccepted_bucket_reference(env, monkeypatch):
    from fastapi import HTTPException

    c, h = env
    ctx = c.app.state.ctx
    rsvp(c, h, "ada", "Online")

    def reject(_purpose, _value, _actor):
        raise HTTPException(403, "wrong upload owner")

    monkeypatch.setattr(ctx.files, "_prepare_upload", reject)
    challenge = c.get("/api/agm/verify/challenge", headers=h["ada"]).json()["challenge"]
    response = c.post("/api/agm/verify", json={"face": "bucket:v1:bad", "id_card": IMG, "challenge": challenge}, headers=h["ada"])
    assert response.status_code == 403
    assert not list(ctx.store.list("agm_checks", uuid=uid(c, h, "ada")))


def test_online_review_queue_roles_position_and_resubmission(env, monkeypatch):
    c, h = env
    ctx = c.app.state.ctx
    c.put("/api/admin/roles", json={"username": "bob", "roles": ["verifier"]}, headers=h["boss"]).raise_for_status()
    base = "/api/admin/agm/verifications"
    assert c.get(base, headers=h["bob"]).status_code == 403
    assert c.get(base, headers=h["ada"]).status_code == 403
    c.put("/api/admin/roles", json={"username": "bob", "roles": ["agm_id_reviewer"]}, headers=h["boss"]).raise_for_status()
    assert c.get("/api/admin/verifications", headers=h["bob"]).status_code == 403
    rsvp(c, h, "ada", "Online")
    rsvp(c, h, "bob", "Online")
    now = ctx.now()
    monkeypatch.setattr(ctx, "now", lambda: now)
    ada = submit_check(c, h, "ada")
    now += 1
    bob = submit_check(c, h, "bob")
    assert ada["position"] == 1 and bob["position"] == 2 and bob["queue_length"] == 2
    assert 8 <= ada["wait_after"] < bob["wait_after"] <= 60
    queue = c.get(base, headers=h["bob"]).json()
    assert [(row["id"], row["position"], row["can_review"]) for row in queue] == [
        (ada["id"], 1, True), (bob["id"], 2, False),
    ]
    assert c.get(f"{base}/{ada['id']}/media", headers=h["bob"]).json()["id_card"] == IMG
    assert c.get(f"{base}/{ada['id']}/media", headers=h["ada"]).status_code == 403
    assert c.get(f"{base}/{bob['id']}/media", headers=h["bob"]).status_code == 403
    assert c.post(f"{base}/{bob['id']}/decision", json={"approve": True}, headers=h["bob"]).status_code == 403
    decision = f"{base}/{ada['id']}/decision"
    assert c.post(decision, json={"approve": False}, headers=h["bob"]).status_code == 422
    c.post(decision, json={"approve": False, "note": "The ID is blurry."}, headers=h["bob"]).raise_for_status()
    assert c.get("/api/agm/verify", headers=h["ada"]).json() == {"status": "rejected", "note": "The ID is blurry."}
    first = c.get("/api/agm/verify", headers=h["bob"]).json()
    assert first["position"] == first["queue_length"] == 1 and first["wait_after"] < bob["wait_after"]
    now += 1
    assert submit_check(c, h, "ada")["position"] == 2


def test_in_person_qr_and_checkin(env):
    c, h = env
    assert c.get("/api/agm/invitation", headers=h["ada"]).json() == {"registered": False, "form": "agm_rsvp"}
    rsvp(c, h, "ada", "In person", pronouns="she/her")
    inv = c.get("/api/agm/invitation", headers=h["ada"]).json()
    assert inv["mode"] == "in_person" and not inv["checked_in"]
    q = c.get("/api/agm/qr", headers=h["ada"]).json()
    assert q["payload"] == uid(c, h, "ada") and q["svg"].startswith("<svg")
    assert c.post("/api/admin/agm/checkin", json={"uuid": q["payload"]}, headers=h["ada"]).status_code == 403
    r = c.post("/api/admin/agm/checkin", json={"uuid": q["payload"]}, headers=h["boss"]).json()
    assert (r["name"], r["pronouns"], r["already_checked_in"]) == ("Ada Test", "she/her", False) and r["message"].startswith("Checked in")
    assert c.post("/api/admin/agm/checkin", json={"uuid": q["payload"].upper()}, headers=h["boss"]).json()["already_checked_in"]
    assert c.get("/api/agm/invitation", headers=h["ada"]).json()["checked_in"]
    assert c.post("/api/admin/agm/checkin", json={"uuid": "nope"}, headers=h["boss"]).status_code == 404
    assert c.post("/api/admin/agm/checkin", json={"uuid": uid(c, h, "bob")}, headers=h["boss"]).status_code == 409  # not registered


def pkce():
    v = "v" * 50
    return v, base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()


def test_online_verifier_gates_zoom_sso(env, monkeypatch):
    c, h = env
    rsvp(c, h, "ada", "Online")
    assert c.post("/api/agm/zoom/join", headers=h["ada"]).status_code == 403
    v, ch = pkce()
    body = {"client_id": "zoom", "redirect_uri": REDIR, "state": "st", "nonce": "n1", "code_challenge": ch}
    assert c.post("/api/sso/authorize", json=body, headers=h["ada"]).status_code == 403  # no ID check yet
    ctx = c.app.state.ctx
    ada = uid(c, h, "ada")
    ctx.store.put("agm_grants", ada, {"uuid": ada, "exp": ctx.now() + 600, "at": ctx.now()})
    r = submit_check(c, h, "ada")
    assert r["status"] == "pending"
    assert c.post("/api/agm/zoom/join", headers=h["ada"]).status_code == 403
    assert c.get("/api/agm/verify", headers=h["ada"]).json()["status"] == "pending"
    assert c.post("/api/admin/agm/verifications/%s/decision" % r["id"], json={"approve": True}, headers=h["boss"]).status_code == 200
    assert c.get(f"/api/admin/agm/verifications/{r['id']}/media", headers=h["boss"]).status_code == 404
    assert ctx.store.get("agm_media", r["id"]) is None
    inv = c.get("/api/agm/invitation", headers=h["ada"]).json()
    assert inv["id_verified"] and inv["zoom_sso_url"] == "https://zoom.example/sso"
    assert c.post("/api/agm/zoom/join", headers=h["ada"]).json()["zoom_url"] == "https://zoom.example/j/1"
    # wrong redirect uri refused
    assert c.post("/api/sso/authorize", json={**body, "redirect_uri": "https://evil.example/"}, headers=h["ada"]).status_code == 400
    url = c.post("/api/sso/authorize", json=body, headers=h["ada"]).json()["redirect"]
    q = parse_qs(urlsplit(url).query)
    assert q["state"] == ["st"] and url.startswith(REDIR)
    form = {"grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": REDIR, "client_id": "zoom", "client_secret": "zsecret"}
    assert c.post("/sso/token", data={**form, "code_verifier": "x" * 50}).status_code == 400  # bad PKCE; code is now burned
    assert c.post("/sso/token", data={**form, "code_verifier": v}).status_code == 400
    q = parse_qs(urlsplit(c.post("/api/sso/authorize", json=body, headers=h["ada"]).json()["redirect"]).query)
    form["code"] = q["code"][0]
    assert c.post("/sso/token", data={**form, "client_secret": "bad", "code_verifier": v}).status_code == 401
    tok = c.post("/sso/token", data={**form, "code_verifier": v})
    assert tok.status_code == 200, tok.text
    t = tok.json()
    assert t["scope"] == "openid profile email"
    payload = json.loads(base64.urlsafe_b64decode(t["id_token"].split(".")[1] + "=="))
    assert payload["aud"] == "zoom" and payload["nonce"] == "n1" and payload["email"] == "ada@x.ca"
    assert payload["sub"] != uid(c, h, "ada")  # pairwise
    jwks = c.get("/sso/jwks").json()["keys"][0]
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    num = lambda s: int.from_bytes(base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)), "big")
    pub = rsa.RSAPublicNumbers(num(jwks["e"]), num(jwks["n"])).public_key()
    hd, bd, sg = t["id_token"].split(".")
    pub.verify(base64.urlsafe_b64decode(sg + "=" * (-len(sg) % 4)), f"{hd}.{bd}".encode(), padding.PKCS1v15(), hashes.SHA256())
    ui = c.get("/sso/userinfo", headers={"Authorization": "Bearer " + t["access_token"]}).json()
    assert ui["sub"] == payload["sub"] and ui["email"] == "ada@x.ca"
    assert c.post("/api/sso/authorize", json={**body, "response_type": "token"}, headers=h["ada"]).status_code == 400
    assert c.post("/api/sso/authorize", json={**body, "scope": "openid admin"}, headers=h["ada"]).status_code == 400
    assert c.post(
        "/api/sso/authorize", json={**body, "code_challenge": "invalid"}, headers=h["ada"]
    ).status_code == 400
    oversized_form = {"grant_type": "authorization_code", "client_id": "zoom", "client_secret": "x" * 5000}
    assert c.post("/sso/token", data=oversized_form).json() == {"error": "invalid_request"}
    too_many_fields = {"grant_type": "authorization_code", **{f"extra{n}": "x" for n in range(16)}}
    assert c.post("/sso/token", data=too_many_fields).json() == {"error": "invalid_request"}

    scoped = c.post(
        "/api/sso/authorize", json={**body, "scope": "openid profile profile"}, headers=h["ada"]
    ).json()
    scoped_code = parse_qs(urlsplit(scoped["redirect"]).query)["code"][0]
    scoped_token = c.post("/sso/token", data={**form, "code": scoped_code, "code_verifier": v}).json()
    scoped_payload = json.loads(base64.urlsafe_b64decode(scoped_token["id_token"].split(".")[1] + "=="))
    assert scoped_token["scope"] == "openid profile"
    assert "email" not in scoped_payload and "given_name" in scoped_payload
    scoped_userinfo = c.get("/sso/userinfo", headers={
        "Authorization": "Bearer " + scoped_token["access_token"],
    }).json()
    assert "email" not in scoped_userinfo and scoped_userinfo["sub"] == scoped_payload["sub"]
    assert c.get("/sso/.well-known/openid-configuration").json()["jwks_uri"].endswith("/sso/jwks")
    assert c.get("/sso/authorize").status_code == 200
    approved_check = ctx.store.get("agm_checks", r["id"])
    monkeypatch.setattr(ctx, "now", lambda: approved_check["admitted_until"])
    assert c.get("/api/agm/verify", headers=h["ada"]).json() == {"status": "none"}
    assert c.post("/api/sso/authorize", json=body, headers=h["ada"]).status_code == 403


def test_in_person_registrant_cannot_use_online_flow(env):
    c, h = env
    rsvp(c, h, "bob", "In person")
    chal = c.get("/api/agm/verify/challenge", headers=h["bob"]).json()["challenge"]
    assert c.post("/api/agm/verify", json={"face": IMG, "id_card": IMG, "challenge": chal}, headers=h["bob"]).status_code == 409
    body = {"client_id": "zoom", "redirect_uri": REDIR}
    assert c.post("/api/sso/authorize", json=body, headers=h["bob"]).status_code == 403
