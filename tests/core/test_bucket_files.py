import base64
import hashlib
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient
from fastapi import HTTPException

from core import create_app
from core.mailer import OutboxMailer
from core.services.bucket_files import COLLECTION, accept_reference, read_reference
from core.settings import Settings
from test_portal import activate, scan, setup_admin_and_user


class MemoryBucket:
    def __init__(self):
        self.objects = {}
        self.versions = []

    def sign(self, key, checksum, size, lifetime):
        self.last_key = key
        return {"url": "https://bucket.invalid/object", "headers": {"x-amz-checksum-sha256": checksum}}

    def read(self, key, size, version=None):
        self.versions.append(version)
        return "version-1", self.objects[key]

    def purge(self, key):
        self.objects.pop(key, None)


def test_bucket_opt_in_requires_durable_storage_and_complete_configuration(tmp_path):
    with pytest.raises(RuntimeError, match="persistent PORTAL_STORE"):
        create_app(Settings(bucket_uploads=True))
    with pytest.raises(RuntimeError, match="PORTAL_BUCKET"):
        create_app(Settings(bucket_uploads=True, store=f"sqlite:{tmp_path / 'portal.sqlite'}"))


@pytest.fixture
def bucket_env(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    bucket = MemoryBucket()
    monkeypatch.setattr("core.services.receipt_bucket.S3Bucket", lambda *args: bucket)
    settings = Settings(secret="s" * 32, admin_emails=("boss@x.ca",), bucket_name="synthetic",
                        bucket_key=pem, bucket_endpoint="http://127.0.0.1:19000")
    mail = OutboxMailer()
    client = TestClient(create_app(settings, mailer=mail))
    admin, user = setup_admin_and_user(client, mail)
    return client, admin, user, bucket


def encrypted(client, purpose, raw, media_type, **metadata):
    config = client.get("/api/auth/files/bucket", params={"purpose": purpose}).json()
    public = serialization.load_der_public_key(base64.b64decode(config["public_key"]))
    identifier = str(uuid4())
    aes_key, nonce = AESGCM.generate_key(bit_length=256), bytes(12)
    ciphertext = AESGCM(aes_key).encrypt(nonce, raw, f"utsu-file-v1:{purpose}:{identifier}".encode())
    wrapped = public.encrypt(aes_key, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                                                  algorithm=hashes.SHA256(), label=None))
    b64 = lambda data: base64.b64encode(data).decode()
    envelope = {"id": identifier, "size": len(raw), "purpose": purpose, "media_type": media_type,
                "nonce": b64(nonce), "wrapped_key": b64(wrapped),
                "checksum": b64(hashlib.sha256(ciphertext).digest()), **metadata}
    return envelope, ciphertext


def upload(client, bucket, headers, purpose, raw, media_type, **metadata):
    envelope, ciphertext = encrypted(client, purpose, raw, media_type, **metadata)
    result = client.post("/api/auth/files/bucket", json=envelope, headers=headers)
    assert result.status_code == 200, result.text
    bucket.objects[bucket.last_key] = ciphertext
    metadata = {**metadata, **({"completion_token": result.json()["completion_token"]}
                              if "completion_token" in result.json() else {})}
    reads = len(bucket.versions)
    completed = client.post(f"/api/auth/files/bucket/{envelope['id']}/complete",
                            json=metadata, headers=headers)
    assert completed.status_code == 202, completed.text
    assert len(bucket.versions) == reads
    assert client.app.state.ctx.services["bucket_files"].verify_requested()["verified"] == 1
    completed = client.post(f"/api/auth/files/bucket/{envelope['id']}/complete",
                            json=metadata, headers=headers)
    assert completed.status_code == 200, completed.text
    return completed.json()["reference"]


def test_identity_uploads_store_only_references_and_survive_flag_rollback(bucket_env):
    client, admin, user, bucket = bucket_env
    ctx = client.app.state.ctx
    assert client.get("/api/auth/files/bucket?purpose=identity").json() == {"enabled": False}
    ctx.settings.bucket_uploads = True
    raw = b"\x89PNG\r\n\x1a\nsynthetic image"
    face = upload(client, bucket, user, "identity", raw, "image/png")
    card = upload(client, bucket, user, "identity", raw + b"2", "image/png")
    assert ctx.upload_quotas.usage(f"user:{ctx.uid('ada')}")["reserved_files"] == 2
    response = client.post("/api/verification", json=scan(client, user, face=face, id_card=card), headers=user)
    assert response.status_code == 201, response.text
    rid = response.json()["id"]
    assert ctx.store.get("media", rid)["face"] == face
    usage = ctx.upload_quotas.usage(f"user:{ctx.uid('ada')}")
    assert usage["used_bytes"] == len(raw) * 2 + 1 and usage["reserved_files"] == 0
    ctx.settings.bucket_uploads = False
    media = client.get(f"/api/admin/verifications/{rid}/media", headers=admin)
    assert base64.b64decode(media.json()["face"].split(",")[1]) == raw
    assert bucket.versions[-1] == "version-1"
    assert client.get(f"/api/admin/verifications/{rid}/media", headers=user).status_code == 403


def test_bucket_enforces_checksum_owner_purpose_quota_and_expiry(bucket_env, monkeypatch):
    client, admin, user, bucket = bucket_env
    ctx = client.app.state.ctx
    activate(client, admin, user)
    clock = [ctx.now()]
    monkeypatch.setattr(ctx, "now", lambda: clock[0])
    ctx.settings.bucket_uploads = True
    ctx.settings.user_storage_bytes = 12
    raw = b"%PDF-fixture"
    envelope, ciphertext = encrypted(client, "cheque", raw, "application/pdf")
    grant = client.post("/api/files/bucket", json=envelope, headers=user)
    assert grant.status_code == 200, grant.text
    key = bucket.last_key
    finish = f"/api/files/bucket/{envelope['id']}/complete"
    assert client.post(finish, json={}, headers=admin).status_code == 404
    other, _ = encrypted(client, "cheque", raw, "application/pdf")
    assert client.post("/api/files/bucket", json=other, headers=user).status_code == 413
    assert ctx.store.get(COLLECTION, other["id"]) is None
    bucket.objects[key] = bytes(len(ciphertext))
    assert client.post(finish, json={}, headers=user).status_code == 202
    service = ctx.services["bucket_files"]
    with pytest.raises(HTTPException) as corrupted:
        service.verify(ctx.store.get(COLLECTION, envelope["id"]))
    assert corrupted.value.status_code == 422
    bucket.objects[key] = ciphertext
    assert service.verify_requested()["verified"] == 1
    reference = client.post(finish, json={}, headers=user).json()["reference"]
    assert client.post(finish, json={}, headers=user).json()["reference"] == reference
    with pytest.raises(HTTPException) as wrong:
        accept_reference(ctx, reference, ctx.uid("ada"), "identity")
    assert wrong.value.status_code == 403
    clock[0] += 5000
    service = ctx.services["bucket_files"]
    counts = service.cleanup()
    assert counts["expired"] == 1
    assert key not in bucket.objects
    assert ctx.upload_quotas.usage(f"user:{ctx.uid('ada')}")["used_bytes"] == 0


def test_cheque_reference_preserves_review_and_personal_quota(bucket_env):
    client, admin, user, bucket = bucket_env
    ctx = client.app.state.ctx
    activate(client, admin, user)
    uid = ctx.uid("ada")
    ctx.settings.bucket_uploads = True
    raw = b"%PDF-synthetic cheque"
    reference = upload(client, bucket, user, "cheque", raw, "application/pdf")
    token = "reverification-token"
    import hmac
    digest = hmac.new(ctx.settings.secret.encode(), f"sap-banking:{uid}:{token}".encode(), hashlib.sha256).hexdigest()
    ctx.store.put("financial_profiles", uid, {"uuid": uid, "status": "reverify_requested",
                                             "request_expires": ctx.now() + 600, "request_hash": digest})
    result = client.put("/api/profile/financial/reverify", headers=user, json={
        "institution_number": "001", "transit_number": "12345", "account_number": "123456",
        "token": token, "void_cheque": reference,
    })
    assert result.status_code == 200, result.text
    stored = ctx.store.get("financial_profiles", uid)["pending"]["void_cheque"]
    assert stored["data_url"] == reference and stored["sha256"] == hashlib.sha256(raw).hexdigest()
    assert ctx.upload_quotas.usage(f"user:{uid}")["used_bytes"] == len(raw)
    assert base64.b64decode(read_reference(ctx, stored["data_url"]).split(",")[1]) == raw


def test_recovery_upload_requires_recovery_proof_without_a_session(bucket_env):
    client, _admin, _user, bucket = bucket_env
    ctx = client.app.state.ctx
    ctx.settings.bucket_uploads = True
    metadata = {"username": "ada", "student_number_trunc": ctx.store.get("users", ctx.uid("ada"))["student_number"],
                "challenge": client.get("/api/verification/challenge").json()["challenge"]}
    envelope, _ = encrypted(client, "recovery", b"\x89PNG\r\n\x1a\nfixture", "image/png", **metadata)
    invalid = client.post("/api/auth/files/bucket", json={**envelope, "student_number_trunc": "0000"})
    assert invalid.status_code == 400
    reference = upload(client, bucket, {}, "recovery", b"\x89PNG\r\n\x1a\nfixture", "image/png", **metadata)
    assert accept_reference(ctx, reference, ctx.uid("ada"), "recovery") == reference
    assert ctx.store.get(COLLECTION, reference.split(":")[2])["purpose"] == "recovery"
