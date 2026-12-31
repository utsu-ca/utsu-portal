from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from core import create_app
from core.dbstore import MemoryStore
from core.dbstore.crypto import PREFIX
from core.mail.live import OutboxMailer
from core.settings import Settings
from test_portal import activate, login, register


def setup_payout():
    inner, mail = MemoryStore(), OutboxMailer()
    client = TestClient(create_app(Settings(secret="s" * 32, admin_emails=("boss@x.ca",)),
                                   store=inner, mailer=mail))
    register(client, mail, "boss", "boss@x.ca", sn="9999999999", first="Bo", last="Ss")
    admin = login(client, mail, "boss")
    register(client, mail, "ada", "ada@x.ca")
    user = login(client, mail, "ada")
    activate(client, admin, user)
    uid = client.app.state.ctx.uid("ada")
    store = client.app.state.ctx.store
    store.put("submissions", f"student_aid_bursary:{uid}", {
        "id": f"student_aid_bursary:{uid}", "form_id": "student_aid_bursary", "uuid": uid,
        "_rev": 1, "status": "accepted", "data": {"private": "hardship secret"},
        "sap_review": {"id": "review-1", "decision": {"approved": True, "amount": 123.45}},
    })
    store.put("financial_profiles", uid, {"uuid": uid, "_rev": 1, "status": "on_file",
              "institution_number": "001", "transit_number": "12345", "account_number": "1234567"})
    return client, inner, store, admin, user, uid


def prepare(client, admin, uid, batch_id):
    return client.put(f"/api/finance/sap/payouts/batches/{batch_id}",
                      json={"items": [{"uid": uid, "revision": 1}],
                            "effective_date": datetime.now(timezone.utc).date().isoformat()}, headers=admin)


def test_prepare_reserve_confirm_staleness_cancel_and_export_block():
    client, inner, store, admin, user, uid = setup_payout()
    candidates = client.get("/api/finance/sap/payouts/candidates", headers=admin)
    assert candidates.status_code == 200
    assert candidates.json()["items"][0]["amount_cents"] == 12345
    assert "hardship secret" not in candidates.text and "1234567" not in candidates.text
    assert client.get("/api/finance/sap/payouts/candidates", headers=user).status_code == 403
    batch_id = str(uuid4())
    response = prepare(client, admin, uid, batch_id)
    assert response.status_code == 200, response.text
    batch = response.json()
    assert batch["status"] == "ready" and batch["total_cents"] == 12345
    assert batch["export_available"] is False
    assert inner.get("sap_payout_batches", batch_id)["record"].startswith(PREFIX)
    assert prepare(client, admin, uid, batch_id).json()["status"] == "ready"
    other = str(uuid4())
    assert prepare(client, admin, uid, other).status_code == 409
    assert client.post(f"/api/finance/sap/payouts/batches/{batch_id}/confirm", headers=admin,
                       json={"revision": batch["revision"], "confirm": True}).json()["status"] == "confirmed"
    assert client.get(f"/api/finance/sap/payouts/batches/{batch_id}/export", headers=admin).status_code == 503
    assert client.post(f"/api/finance/sap/payouts/batches/{batch_id}/submission", headers=admin,
                       json={"revision": 3, "submitted_on": "2025-11-01", "reference": "synthetic"}).status_code == 409
    store.update("financial_profiles", uid, lambda bank: {**bank, "status": "reverify_requested"})
    detail = client.get(f"/api/finance/sap/payouts/batches/{batch_id}", headers=admin).json()
    assert detail["stale"] is True
    assert client.post(f"/api/finance/sap/payouts/batches/{batch_id}/cancel", headers=admin,
                       json={"confirm": True}).json()["status"] == "cancelled"
    store.update("financial_profiles", uid, lambda bank: {**bank, "status": "on_file"})
    assert prepare(client, admin, uid, other).status_code == 409
    assert client.post(f"/api/finance/sap/payouts/batches/{other}/cancel", headers=admin,
                       json={"confirm": True}).status_code == 200
    assert prepare(client, admin, uid, str(uuid4())).json()["status"] == "ready"


def test_concurrent_batches_cannot_reserve_the_same_award():
    client, inner, _, admin, _, uid = setup_payout()
    ids = [str(uuid4()), str(uuid4())]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda key: prepare(client, admin, uid, key), ids))
    assert sorted(result.status_code for result in results) == [200, 409]
    assert len(inner.list("sap_payout_reservations")) == 1


def test_manual_reconciliation_holds_unknown_and_returned_outcomes():
    client, _, store, admin, _, uid = setup_payout()
    batch_id = str(uuid4())
    batch = prepare(client, admin, uid, batch_id).json()
    award = batch["items"][0]["award_id"]
    store.update("sap_payout_batches", batch_id, lambda current: {**current, "status": "exported"})
    exported = client.get(f"/api/finance/sap/payouts/batches/{batch_id}", headers=admin).json()
    sent = client.post(f"/api/finance/sap/payouts/batches/{batch_id}/submission", headers=admin,
                       json={"revision": exported["revision"], "submitted_on": "2025-11-01",
                             "reference": "synthetic-bank-file"})
    assert sent.status_code == 200
    path = f"/api/finance/sap/payouts/batches/{batch_id}/items/{award}/outcome"
    unknown = client.post(path, headers=admin,
                          json={"revision": sent.json()["revision"], "outcome": "unknown", "reference": "pending"})
    assert unknown.json()["unresolved"] == 1
    assert client.post(f"/api/finance/sap/payouts/batches/{batch_id}/cancel", headers=admin,
                       json={"confirm": True}).status_code == 409
    returned = client.post(path, headers=admin, json={"revision": unknown.json()["revision"], "outcome": "returned",
                                                      "reference": "bank-return"})
    assert returned.json()["items"][0]["state"] == "returned"
    assert returned.json()["unresolved"] == 1
    assert client.post(path, headers=admin, json={"revision": returned.json()["revision"], "outcome": "paid",
                                                 "reference": "no-evidence"}).status_code == 409
    assert prepare(client, admin, uid, str(uuid4())).status_code == 409


def test_interrupted_reservation_can_resume_with_same_batch_id(monkeypatch):
    client, inner, _, admin, _, uid = setup_payout()
    batch_id = str(uuid4())
    create = inner.create
    def interrupt(col, key, doc):
        if col == "sap_payout_reservations":
            raise RuntimeError("interrupted")
        return create(col, key, doc)
    monkeypatch.setattr(inner, "create", interrupt)
    with pytest.raises(RuntimeError, match="interrupted"):
        prepare(client, admin, uid, batch_id)
    assert inner.get("sap_payout_batches", batch_id) is not None
    monkeypatch.setattr(inner, "create", create)
    response = prepare(client, admin, uid, batch_id)
    assert response.status_code == 200 and response.json()["status"] == "ready"
    assert len(inner.list("sap_payout_reservations")) == 1


def test_cancel_racing_reservation_never_produces_an_export_and_can_be_retried(monkeypatch):
    client, inner, store, admin, _, uid = setup_payout()
    batch_id = str(uuid4())
    create = inner.create
    reached, resume = Event(), Event()
    def paused(col, key, doc):
        if col == "sap_payout_reservations":
            reached.set()
            assert resume.wait(10)
        return create(col, key, doc)
    monkeypatch.setattr(inner, "create", paused)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(prepare, client, admin, uid, batch_id)
        assert reached.wait(10)
        cancel = client.post(f"/api/finance/sap/payouts/batches/{batch_id}/cancel",
                             headers=admin, json={"confirm": True})
        assert cancel.json()["status"] == "cancelled"
        resume.set()
        assert future.result().status_code == 409
    assert client.get(f"/api/finance/sap/payouts/batches/{batch_id}/export", headers=admin).status_code == 503
    assert client.post(f"/api/finance/sap/payouts/batches/{batch_id}/cancel",
                       headers=admin, json={"confirm": True}).status_code == 200
    assert store.list("sap_payout_reservations")[0]["record"]["state"] == "released"


def test_fractional_cent_awards_are_held_for_review():
    client, _, store, admin, _, uid = setup_payout()
    key = f"student_aid_bursary:{uid}"
    store.update("submissions", key, lambda doc: {**doc, "sap_review": {
        **doc["sap_review"], "decision": {"approved": True, "amount": 12.345}}})
    candidate = client.get("/api/finance/sap/payouts/candidates", headers=admin).json()["items"][0]
    assert candidate["amount_cents"] is None
    assert "exact amount in cents" in candidate["errors"][0]
