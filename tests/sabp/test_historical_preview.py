import csv
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
from fastapi.testclient import TestClient

from core import create_app, security
from core.access.identity import RemoteIdentity
from core.authsvc import create_auth_app
from core.dbstore import MemoryStore, SQLiteStore
from core.dbstore.crypto import PREFIX
from core.mail.live import OutboxMailer
from core.pagination import PageOrder
from core.security.protection import FINANCIAL_AUDIT_COLLECTIONS, JSON_SENSITIVE, SENSITIVE
from core.services.forms import FormRegistry, FormsRuntime
from core.settings import Settings
from sabp.historical_import import HistoricalImportError, parse_historical_csv
from test_portal import activate, login, register


HEADERS = ["source", "email", "student_number", "terms", "decision", "awarded_amount", "decided_on", "answer"]


def export(*rows):
    output = io.StringIO(newline="")
    extra = sorted({key for row in rows for key in row} - set(HEADERS))
    writer = csv.DictWriter(output, fieldnames=[*HEADERS, *extra])
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


def record(**values):
    return {
        "source": "legacy-1", "email": "ada@x.ca", "student_number": "",
        "terms": "Fall 2025", "decision": "approved", "awarded_amount": "123.45",
        "decided_on": "2025-11-01", "answer": "private historical response", **values,
    }


def test_preview_validation_detects_duplicates_and_preserves_source_answers():
    rows = parse_historical_csv(export(record(), record(source="LEGACY-1")), date(2026, 12, 27))
    assert [row["errors"] for row in rows] == [["duplicate source"], ["duplicate source"]]
    assert rows[0]["amount_cents"] == 12345
    assert rows[0]["answers"]["answer"] == "private historical response"


@pytest.mark.parametrize("changes", [
    {"decision": ""},
    {"awarded_amount": "2.001"},
    {"decision": "rejected", "awarded_amount": "1"},
    {"terms": "Fall 2025; fall 2025"},
    {"decided_on": "2999-01-01"},
    {"email": "", "student_number": ""},
    {"student_number": "id1234567890"},
])
def test_preview_rejects_ambiguous_decisions(changes):
    row = parse_historical_csv(export(record(**changes)), date(2026, 12, 27))[0]
    assert row["errors"]


def test_preview_requires_all_headers():
    with pytest.raises(HistoricalImportError, match="missing required columns"):
        parse_historical_csv("source,email\nx,a@example.ca\n", date(2026, 12, 27))


def test_preview_reports_start_line_after_multiline_answer():
    rows = parse_historical_csv(export(record(answer="one\ntwo"), record(source="legacy-2")), date(2026, 12, 27))
    assert [row["line"] for row in rows] == [2, 4]


def test_past_payment_requires_explicit_complete_evidence():
    today = date(2026, 12, 27)
    assert parse_historical_csv(export(record()), today)[0]["payment"] is None
    fields = {"payment_status": "paid", "payment_date": "2025-11-02", "payment_amount": "12.34",
              "payment_reference": "synthetic-1"}
    row = parse_historical_csv(export(record(**fields)), today)[0]
    assert row["payment"] == {"amount_cents": 1234, "date": "2025-11-02", "reference": "synthetic-1"}
    assert parse_historical_csv(export(record(**{**fields, "payment_reference": ""})), today)[0]["errors"]


def test_admin_preview_matches_without_writing_or_exposing_answers():
    store, mail = MemoryStore(), OutboxMailer()
    client = TestClient(create_app(Settings(secret="s" * 32, admin_emails=("boss@x.ca",)),
                                   store=store, mailer=mail))
    register(client, mail, "boss", "boss@x.ca", sn="9999999999", first="Bo", last="Ss")
    admin = login(client, mail, "boss")
    register(client, mail, "ada", "ada@x.ca")
    user = login(client, mail, "ada")
    uid = client.app.state.ctx.uid("ada")
    body = {"csv": export(record())}
    assert client.post("/api/admin/sap/history/preview", json=body, headers=user).status_code == 403
    response = client.post("/api/admin/sap/history/preview", json=body, headers=admin)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["items"][0]["candidate_uuid"] == uid
    assert preview["items"][0]["errors"] == []
    assert preview["import_available"] is True
    assert "private historical response" not in response.text
    assert store.get("submissions", f"student_aid_bursary:{uid}") is None
    conflict = client.post(
        "/api/admin/sap/history/preview",
        json={"csv": export(record(student_number="9999999999"))},
        headers=admin,
    )
    assert conflict.status_code == 200
    assert conflict.json()["items"][0]["candidate_uuid"] is None
    assert conflict.json()["items"][0]["errors"] == ["identity fields match different accounts"]
    missing = client.post(
        "/api/admin/sap/history/preview",
        json={"csv": export(record(email="unknown@x.ca"))},
        headers=admin,
    )
    assert missing.json()["items"][0]["errors"] == ["identity could not be matched"]
    own = client.post(
        "/api/admin/sap/history/preview",
        json={"csv": export(record(email="boss@x.ca"))},
        headers=admin,
    )
    assert own.json()["items"][0]["errors"] == ["cannot import your own student aid decision"]


def test_confirmed_history_only_import_is_private_idempotent_and_preserved():
    store, mail = MemoryStore(), OutboxMailer()
    client = TestClient(create_app(Settings(secret="s" * 32, admin_emails=("boss@x.ca",)),
                                   store=store, mailer=mail))
    register(client, mail, "boss", "boss@x.ca", sn="9999999999", first="Bo", last="Ss")
    admin = login(client, mail, "boss")
    register(client, mail, "ada", "ada@x.ca")
    user = login(client, mail, "ada")
    activate(client, admin, user)
    roster = "First Name,Last Name,Truncated Student Number,Faculty,Division\nAda,Lovelace,xxxxx6789x,ARTSC,UC\n"
    assert client.post("/api/admin/roster", json={"csv": roster}, headers=admin).status_code == 200
    uid = client.app.state.ctx.uid("ada")
    text = export(record(terms="Fall 2026", payment_status="paid", payment_date="2025-11-02",
                         payment_amount="12.34", payment_reference="synthetic-payment"))
    preview = client.post("/api/admin/sap/history/preview", json={"csv": text}, headers=admin).json()["items"][0]
    request = {"csv": text, "line": preview["line"], "digest": preview["digest"], "candidate_uuid": uid,
               "revision": preview["revision"], "confirm": True}
    assert client.post("/api/admin/sap/history/commit", json=request, headers=user).status_code == 403
    assert client.post("/api/admin/sap/history/commit", json={**request, "confirm": False}, headers=admin).status_code == 422
    response = client.post("/api/admin/sap/history/commit", json=request, headers=admin)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "imported"
    assert client.post("/api/admin/sap/history/commit", json=request, headers=admin).json()["status"] == "already_imported"
    stored = store.get("submissions", f"student_aid_bursary:{uid}")
    assert stored["sap_previous"].startswith(PREFIX)
    assert "private historical response" not in str(stored)
    assert client.get("/api/me/sap", headers=user).json() is None
    assert client.get("/api/me/submissions", headers=user).json() == []
    assert client.get("/api/admin/sap/applications", headers=admin).json()["items"] == []
    assert client.put("/api/sap/banking", json={"institution_number": "001", "transit_number": "00001",
                                                "account_number": "12345"}, headers=user).status_code == 409
    assert len(client.get("/api/me/sap/history", headers=user).json()) == 1
    admin_history = client.get(f"/api/admin/sap/applications/{uid}/history", headers=admin).json()
    assert admin_history[0]["legacy"]["answers"]["answer"] == "private historical response"
    assert admin_history[0]["past_payment"]["amount_cents"] == 1234
    form = client.get("/api/forms/student_aid_bursary/static").json()
    data = {"terms": ["Fall 2026"], "enrolment": "Full-time", "monthly_income": 500,
            "monthly_expenses": 1500, "amount_requested": 1000, "hardship": "Financial hardship. " * 4,
            "contact_email": "student@example.ca", "consent": True, "bursary_type": "Academic Pursuits Bursary"}
    body = {"version": form["version"], "hash": form["hash"], "data": data}
    assert client.put("/api/forms/student_aid_bursary/submission", json=body, headers=user).status_code == 409
    body["data"]["terms"] = ["Winter 2027"]
    assert client.put("/api/forms/student_aid_bursary/submission", json=body, headers=user).status_code == 200
    assert len(client.get("/api/me/sap/history", headers=user).json()) == 1


def test_history_only_documents_are_excluded_from_all_form_pages():
    store = MemoryStore()
    view = FormsRuntime(store, FormRegistry({"test": "test"})).for_owner("test")
    for name in ("a", "b", "c", "d", "e"):
        store.put("submissions", f"test:{name}", {"id": f"test:{name}", "form_id": "test",
                                                   "history_only": name in {"a", "b", "d"}})
    order = (PageOrder("id", str),)
    assert view.submission("test", "a") is None
    assert view.stored_submission("test", "a")["history_only"]
    assert [doc["id"] for doc in view.page_submissions("test", order_by=order, after=None, limit=1)] == ["test:c"]
    assert [doc["id"] for doc in view.page_submissions("test", order_by=order, after=("test:c",), limit=1)] == ["test:e"]
    assert [doc["id"] for doc in view.submissions("test")] == ["test:c", "test:e"]


def test_same_source_cannot_be_committed_to_two_accounts_concurrently():
    store, mail = MemoryStore(), OutboxMailer()
    client = TestClient(create_app(Settings(secret="s" * 32, admin_emails=("boss@x.ca",)),
                                   store=store, mailer=mail))
    register(client, mail, "boss", "boss@x.ca", sn="9999999999", first="Bo", last="Ss")
    admin = login(client, mail, "boss")
    register(client, mail, "ada", "ada@x.ca", sn="1234567890")
    register(client, mail, "grace", "grace@x.ca", sn="1111111111")
    requests = []
    for email in ("ada@x.ca", "grace@x.ca"):
        text = export(record(email=email))
        item = client.post("/api/admin/sap/history/preview", json={"csv": text}, headers=admin).json()["items"][0]
        requests.append({"csv": text, "line": item["line"], "digest": item["digest"],
                         "candidate_uuid": item["candidate_uuid"], "revision": item["revision"], "confirm": True})
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda body: client.post("/api/admin/sap/history/commit", json=body, headers=admin),
                                requests))
    assert sorted(result.status_code for result in results) == [200, 409]
    assert len(store.list("sap_history_sources")) == 1
    assert len(store.list("submissions", form_id="student_aid_bursary")) == 1
    assert store.list("sap_history_sources")[0]["record"].startswith(PREFIX)


def test_interrupted_import_can_retry_and_validation_does_not_echo_csv(monkeypatch):
    store, mail = MemoryStore(), OutboxMailer()
    client = TestClient(create_app(Settings(secret="s" * 32, admin_emails=("boss@x.ca",)),
                                   store=store, mailer=mail))
    register(client, mail, "boss", "boss@x.ca", sn="9999999999", first="Bo", last="Ss")
    admin = login(client, mail, "boss")
    register(client, mail, "ada", "ada@x.ca")
    text = export(record())
    item = client.post("/api/admin/sap/history/preview", json={"csv": text}, headers=admin).json()["items"][0]
    request = {"csv": text, "line": item["line"], "digest": item["digest"],
               "candidate_uuid": item["candidate_uuid"], "revision": item["revision"], "confirm": True}
    malformed = client.post("/api/admin/sap/history/commit", json={"csv": text}, headers=admin)
    assert malformed.status_code == 422
    assert "private historical response" not in malformed.text
    original_create = store.create
    def interrupted(col, key, doc):
        if col == "submissions":
            raise RuntimeError("simulated interruption")
        return original_create(col, key, doc)
    monkeypatch.setattr(store, "create", interrupted)
    with pytest.raises(RuntimeError, match="simulated interruption"):
        client.post("/api/admin/sap/history/commit", json=request, headers=admin)
    assert len(store.list("sap_history_sources")) == 1
    monkeypatch.setattr(store, "create", original_create)
    response = client.post("/api/admin/sap/history/commit", json=request, headers=admin)
    assert response.status_code == 200 and response.json()["status"] == "imported"


def test_import_fails_closed_for_unverified_store():
    class CustomStore(MemoryStore):
        pass

    store, mail = CustomStore(), OutboxMailer()
    client = TestClient(create_app(Settings(secret="s" * 32, admin_emails=("boss@x.ca",)),
                                   store=store, mailer=mail))
    register(client, mail, "boss", "boss@x.ca", sn="9999999999", first="Bo", last="Ss")
    admin = login(client, mail, "boss")
    register(client, mail, "ada", "ada@x.ca")
    text = export(record())
    preview = client.post("/api/admin/sap/history/preview", json={"csv": text}, headers=admin).json()
    assert preview["import_available"] is False
    item = preview["items"][0]
    response = client.post("/api/admin/sap/history/commit", headers=admin,
                           json={"csv": text, "line": item["line"], "digest": item["digest"],
                                 "candidate_uuid": item["candidate_uuid"], "revision": 0, "confirm": True})
    assert response.status_code == 503
    assert store.list("sap_history_sources") == []


def test_preview_reports_already_imported_retry_pending_overlap_and_source_conflict(monkeypatch):
    store, mail = MemoryStore(), OutboxMailer()
    client = TestClient(create_app(Settings(secret="s" * 32, admin_emails=("boss@x.ca",)),
                                   store=store, mailer=mail))
    register(client, mail, "boss", "boss@x.ca", sn="9999999999", first="Bo", last="Ss")
    admin = login(client, mail, "boss")
    register(client, mail, "ada", "ada@x.ca", sn="1234567890")
    register(client, mail, "grace", "grace@x.ca", sn="1111111111")
    ada_uid = client.app.state.ctx.uid("ada")
    grace_uid = client.app.state.ctx.uid("grace")
    text = export(record(terms="Fall 2025"))

    original_create = store.create

    def interrupt(col, key, doc):
        if col == "submissions":
            raise RuntimeError("interrupted")
        return original_create(col, key, doc)

    preview = client.post("/api/admin/sap/history/preview", json={"csv": text}, headers=admin).json()["items"][0]
    assert preview["status"] == "ready"
    assert preview["retry_pending"] is False
    assert preview["has_active_application"] is False
    assert preview["has_history"] is False
    monkeypatch.setattr(store, "create", interrupt)
    with pytest.raises(RuntimeError, match="interrupted"):
        client.post("/api/admin/sap/history/commit", headers=admin,
                    json={"csv": text, "line": preview["line"], "digest": preview["digest"],
                          "candidate_uuid": ada_uid, "revision": 0, "confirm": True})
    monkeypatch.setattr(store, "create", original_create)
    resumed = client.post("/api/admin/sap/history/preview", json={"csv": text}, headers=admin).json()["items"][0]
    assert resumed["status"] == "ready" and resumed["retry_pending"] is True

    other_account = export(record(email="grace@x.ca", terms="Winter 2026"))
    conflict = client.post("/api/admin/sap/history/preview", json={"csv": other_account}, headers=admin).json()["items"][0]
    assert conflict["status"] == "error"
    assert conflict["errors"] == ["source reference is reserved for another import"]
    assert ada_uid not in str(conflict)

    assert client.post("/api/admin/sap/history/commit", headers=admin,
                       json={"csv": text, "line": resumed["line"], "digest": resumed["digest"],
                             "candidate_uuid": ada_uid, "revision": 0, "confirm": True}).status_code == 200
    done = client.post("/api/admin/sap/history/preview", json={"csv": text}, headers=admin).json()["items"][0]
    assert done["status"] == "already_imported" and done["already_imported"] is True and done["has_history"] is True
    assert done["retry_pending"] is False

    overlap_text = export(record(source="legacy-2", terms="fall 2025"))
    overlap = client.post("/api/admin/sap/history/preview", json={"csv": overlap_text}, headers=admin).json()["items"][0]
    assert overlap["status"] == "error"
    assert overlap["errors"] == ["historical terms overlap an existing application"]
    assert grace_uid != ada_uid


def test_sqlite_and_split_auth_support_atomic_history_import(tmp_path):
    sqlite_store = SQLiteStore(str(tmp_path / "portal.db"))
    mail = OutboxMailer()
    svc_token = "svc-" + "t" * 40
    auth_app = create_auth_app(Settings(secret="a" * 40, admin_emails=("boss@x.ca",), service_token=svc_token),
                               MemoryStore(), mail)
    auth_client = TestClient(auth_app)
    pub = security.public_pem(auth_app.state.ctx.identity.key)

    def fetch(path, body=None):
        headers = {"Authorization": "Bearer " + svc_token}
        r = auth_client.post(path, json=body, headers=headers) if body is not None else auth_client.get(path, headers=headers)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()

    portal = TestClient(create_app(Settings(secret="p" * 40), sqlite_store, mail,
                                   identity=RemoteIdentity(pub, fetch)))
    register(auth_client, mail, "boss", "boss@x.ca", sn="9999999999", first="Bo", last="Ss")
    admin = login(auth_client, mail, "boss")
    register(auth_client, mail, "ada", "ada@x.ca")
    text = export(record())
    preview = portal.post("/api/admin/sap/history/preview", json={"csv": text}, headers=admin)
    assert preview.status_code == 200 and preview.json()["import_available"] is True
    item = preview.json()["items"][0]
    commit = portal.post("/api/admin/sap/history/commit", headers=admin,
                         json={"csv": text, "line": item["line"], "digest": item["digest"],
                               "candidate_uuid": item["candidate_uuid"], "revision": item["revision"], "confirm": True})
    assert commit.status_code == 200 and commit.json()["status"] == "imported"
    assert sqlite_store.get("sap_history_sources", list(sqlite_store.list("sap_history_sources"))[0]["id"])["record"].startswith(PREFIX)


def test_new_sap_collections_remain_protected_when_plugin_disabled():
    for collection in ("sap_history_sources", "sap_payout_batches", "sap_payout_reservations"):
        assert "record" in SENSITIVE[collection]
        assert (collection, "record") in JSON_SENSITIVE
        assert collection in FINANCIAL_AUDIT_COLLECTIONS
    app = create_app(Settings(secret="s" * 32, enabled_plugins=()), MemoryStore(), OutboxMailer())
    inner = app.state.ctx.store
    inner.put("sap_history_sources", "k", {"id": "k", "record": {"source": "secret"}})
    raw = app.state.ctx.store.inner.inner.inner.get("sap_history_sources", "k")
    assert raw["record"].startswith(PREFIX)
