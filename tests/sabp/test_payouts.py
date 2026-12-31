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
from core.services.banking import BankingOperations, DestroyBankingIn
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
    store.update("submissions", key, lambda doc: {**doc, "sap_review": {
        **doc["sap_review"], "decision": {"approved": True, "amount": 12.34, "amount_cents": 1235}}})
    candidate = client.get("/api/finance/sap/payouts/candidates", headers=admin).json()["items"][0]
    assert "disagree" in candidate["errors"][0]


def test_returned_item_stays_held_until_resolved_and_retry_keeps_history():
    client, inner, store, admin, _, uid = setup_payout()
    batch_id = str(uuid4())
    batch = prepare(client, admin, uid, batch_id).json()
    award = batch["items"][0]["award_id"]
    assert batch["item_count"] == 1 and batch["unresolved_cents"] == 12345 and batch["paid_cents"] == 0
    assert "TD bank channel specification" in batch["export_blocked_reason"]
    store.update("sap_payout_batches", batch_id, lambda current: {**current, "status": "exported"})
    exported = client.get(f"/api/finance/sap/payouts/batches/{batch_id}", headers=admin).json()
    sent = client.post(f"/api/finance/sap/payouts/batches/{batch_id}/submission", headers=admin,
                       json={"revision": exported["revision"], "submitted_on": "2025-11-01",
                             "reference": "synthetic-bank-file"}).json()
    outcome_path = f"/api/finance/sap/payouts/batches/{batch_id}/items/{award}/outcome"
    resolve_path = f"/api/finance/sap/payouts/batches/{batch_id}/items/{award}/resolve"
    unknown = client.post(outcome_path, headers=admin,
                          json={"revision": sent["revision"], "outcome": "unknown", "reference": "pending"}).json()
    assert unknown["unknown_count"] == 1 and unknown["held_count"] == 1
    assert client.post(resolve_path, headers=admin,
                       json={"revision": unknown["revision"], "action": "release_for_retry",
                             "reference": "too-early", "confirm": True}).status_code == 409
    returned = client.post(outcome_path, headers=admin,
                           json={"revision": unknown["revision"], "outcome": "returned", "reference": "nsf"}).json()
    assert returned["items"][0]["state"] == "returned"
    assert store.get("sap_payout_reservations", award)["record"]["state"] == "returned"
    assert prepare(client, admin, uid, str(uuid4())).status_code == 409
    resolved = client.post(resolve_path, headers=admin,
                           json={"revision": returned["revision"], "action": "release_for_retry",
                                 "reference": "return-verified", "confirm": True}).json()
    assert resolved["status"] == "closed" and resolved["unresolved"] == 0 and resolved["paid_cents"] == 0
    assert store.get("sap_payout_reservations", award)["record"]["state"] == "released"
    assert client.post(resolve_path, headers=admin,
                       json={"revision": resolved["revision"], "action": "release_for_retry",
                             "reference": "return-verified", "confirm": True}).status_code == 200
    candidate = client.get("/api/finance/sap/payouts/candidates", headers=admin).json()["items"][0]
    assert candidate["reserved"] is False and candidate["prior_attempts"] == 1
    retry_id = str(uuid4())
    retried = prepare(client, admin, uid, retry_id).json()
    assert retried["status"] == "ready"
    assert inner.get("sap_payout_batches", retry_id)["record"].startswith(PREFIX)
    history = store.get("sap_payout_reservations", award)["record"]["history"]
    assert [entry["attempt"] for entry in history if entry["action"] == "reserved"] == [1, 2]

    store.update("sap_payout_batches", retry_id, lambda current: {**current, "status": "exported"})
    exported2 = client.get(f"/api/finance/sap/payouts/batches/{retry_id}", headers=admin).json()
    sent2 = client.post(f"/api/finance/sap/payouts/batches/{retry_id}/submission", headers=admin,
                        json={"revision": exported2["revision"], "submitted_on": "2025-11-02",
                              "reference": "synthetic-bank-file-2"}).json()
    rej = client.post(f"/api/finance/sap/payouts/batches/{retry_id}/items/{award}/outcome", headers=admin,
                      json={"revision": sent2["revision"], "outcome": "rejected", "reference": "closed-acct"}).json()
    cancelled = client.post(f"/api/finance/sap/payouts/batches/{retry_id}/items/{award}/resolve", headers=admin,
                            json={"revision": rej["revision"], "action": "cancel_award",
                                  "reference": "void-award", "confirm": True}).json()
    assert cancelled["status"] == "closed"
    assert prepare(client, admin, uid, str(uuid4())).status_code == 409


def test_self_payout_actions_are_forbidden_and_bank_lock_blocks_mutations():
    client, _, store, admin, user, uid = setup_payout()
    ctx = client.app.state.ctx
    batch_id = str(uuid4())
    batch = prepare(client, admin, uid, batch_id).json()
    bank = store.get("financial_profiles", uid)
    ops = BankingOperations(ctx, audit_owner="sap")
    actor = {"uuid": ctx.uid("boss")}
    ops.acquire_payout_lock(uid, batch_id, bank["_rev"], actor)
    ops.acquire_payout_lock(uid, batch_id, bank["_rev"], actor)  # idempotent
    with pytest.raises(Exception) as exc:
        ops.destroy(uid, DestroyBankingIn(confirm=True), actor)
    assert getattr(exc.value, "status_code", None) == 409
    assert client.post(f"/api/finance/sap/banking/{uid}/validation-failed", headers=admin).status_code == 409
    ops.release_payout_lock(uid, "wrong-batch", actor)
    assert store.get("financial_profiles", uid).get("payout_lock")
    ops.release_payout_lock(uid, batch_id, actor)
    assert not store.get("financial_profiles", uid).get("payout_lock")

    assert client.put("/api/admin/roles", json={"username": "ada", "roles": ["sap_finance"]},
                      headers=admin).status_code == 200
    assert client.post(f"/api/finance/sap/payouts/batches/{batch_id}/confirm", headers=user,
                       json={"revision": batch["revision"], "confirm": True}).status_code == 403
    assert client.post(f"/api/finance/sap/payouts/batches/{batch_id}/cancel", headers=user,
                       json={"confirm": True}).status_code == 403
