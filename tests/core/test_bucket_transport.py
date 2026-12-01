"""Live S3 contract check; run only against the isolated synthetic test service."""
import base64
import hashlib
import os
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

from core.filesvc.buckets import BucketError, BucketUnavailable, S3Bucket


def test_bucket_read_distinguishes_missing_object_from_provider_outage(monkeypatch):
    from botocore.exceptions import EndpointConnectionError
    from botocore.stub import Stubber

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    bucket = S3Bucket("synthetic", "us-east-1", "http://127.0.0.1:19000")
    with Stubber(bucket.client) as stub:
        stub.add_client_error("get_object", service_error_code="NoSuchKey", http_status_code=404)
        with pytest.raises(BucketError) as missing:
            bucket.read("missing", 10)
        assert not isinstance(missing.value, BucketUnavailable)
        stub.add_client_error("get_object", service_error_code="SlowDown", http_status_code=503)
        with pytest.raises(BucketUnavailable):
            bucket.read("busy", 10)

    def unavailable(**kwargs):
        raise EndpointConnectionError(endpoint_url="http://127.0.0.1:19000")

    monkeypatch.setattr(bucket.client, "get_object", unavailable)
    with pytest.raises(BucketUnavailable):
        bucket.read("offline", 10)


def test_presigned_bucket_contract(monkeypatch):
    endpoint = os.getenv("TEST_RECEIPT_BUCKET_ENDPOINT")
    if not endpoint:
        pytest.skip("start the isolated bucket test service and set TEST_RECEIPT_BUCKET_ENDPOINT")
    import httpx

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "portal-test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "portal-test-only")
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
    name = f"test-receipts-{uuid4().hex}"
    bucket = S3Bucket(name, "us-east-1", endpoint)
    key = "receipts/v1/synthetic"
    data = b"opaque-encrypted-fixture"
    checksum = base64.b64encode(hashlib.sha256(data).digest()).decode()
    bucket.client.create_bucket(Bucket=name)
    try:
        bucket.client.put_bucket_versioning(Bucket=name, VersioningConfiguration={"Status": "Enabled"})
        origin = "http://127.0.0.1:8000"
        bucket.client.put_bucket_cors(Bucket=name, CORSConfiguration={"CORSRules": [{
            "AllowedOrigins": [origin], "AllowedMethods": ["PUT"],
            "AllowedHeaders": ["Content-Type", "If-None-Match", "x-amz-checksum-sha256"],
        }]})
        grant = bucket.sign(key, checksum, len(data), 60)
        preflight = httpx.options(grant["url"], headers={
            "Origin": origin, "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "content-type,if-none-match,x-amz-checksum-sha256",
        }, timeout=5)
        assert preflight.is_success, preflight.text
        assert preflight.headers["Access-Control-Allow-Origin"] == origin
        signed = parse_qs(urlsplit(grant["url"]).query)["X-Amz-SignedHeaders"][0].split(";")
        assert {"content-length", "x-amz-checksum-sha256", "if-none-match"} <= set(signed)
        wrong_content = httpx.put(grant["url"], content=b"x" * len(data), headers=grant["headers"], timeout=5)
        assert wrong_content.status_code >= 400
        wrong_size = httpx.put(grant["url"], content=data + b"x", headers=grant["headers"], timeout=5)
        assert wrong_size.status_code >= 400
        put = httpx.put(grant["url"], content=data, headers=grant["headers"], timeout=5)
        assert put.is_success, put.text
        version, stored = bucket.read(key, len(data))
        assert stored == data and bucket.read(key, len(data), version) == (version, data)
        replay = httpx.put(grant["url"], content=data, headers=grant["headers"], timeout=5)
        assert replay.status_code == 412
    finally:
        bucket.purge(key)
        bucket.client.delete_bucket(Bucket=name)


def test_real_bucket_upload_api_verifier_and_review(monkeypatch, tmp_path):
    endpoint = os.getenv("TEST_RECEIPT_BUCKET_ENDPOINT")
    if not endpoint:
        pytest.skip("set TEST_RECEIPT_BUCKET_ENDPOINT for the isolated S3 service")
    import httpx
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from fastapi.testclient import TestClient

    from core import create_app
    from core.mail.live import OutboxMailer
    from core.settings import Settings
    from test_bucket_files import encrypted
    from test_portal import scan, setup_admin_and_user

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "portal-test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "portal-test-only")
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
    name = f"test-flow-{uuid4().hex}"
    transport = S3Bucket(name, "us-east-1", endpoint)
    transport.client.create_bucket(Bucket=name)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    object_key = None
    try:
        transport.client.put_bucket_versioning(Bucket=name, VersioningConfiguration={"Status": "Enabled"})
        settings = Settings(secret="s" * 32, store=f"sqlite:{tmp_path / 'portal.sqlite'}",
                            admin_emails=("boss@x.ca",), bucket_name=name, bucket_endpoint=endpoint, bucket_key=pem,
                            bucket_rotation_days=1)
        mail = OutboxMailer()
        client = TestClient(create_app(settings, mailer=mail))
        admin, user = setup_admin_and_user(client, mail)
        settings.bucket_uploads = True
        keys = client.app.state.ctx.services["bucket_files"].keys
        original = keys.current()
        clock = keys.now()
        keys.now = lambda: clock + 86400
        assert keys.current().public_key().public_numbers() != original.public_key().public_numbers()
        raw = b"\x89PNG\r\n\x1a\nsynthetic-only"
        envelope, ciphertext = encrypted(client, "identity", raw, "image/png")
        object_key = f"files/v1/{envelope['id']}"
        grant = client.post("/api/auth/files/bucket", json=envelope, headers=user).json()
        result = httpx.put(grant["url"], content=ciphertext, headers=grant["headers"], timeout=5)
        assert result.is_success, result.text
        finish = f"/api/auth/files/bucket/{envelope['id']}/complete"
        assert client.post(finish, json={}, headers=user).status_code == 202
        # A separate invocation opens the same durable store and verifies the queued object.
        from core.filesvc.verify import main
        monkeypatch.setenv("PORTAL_SECRET", settings.secret)
        monkeypatch.setenv("PORTAL_STORE", settings.store)
        monkeypatch.setenv("PORTAL_BUCKET", name)
        monkeypatch.setenv("PORTAL_BUCKET_ENDPOINT", endpoint)
        monkeypatch.setenv("PORTAL_BUCKET_KEY", pem)
        monkeypatch.setenv("PORTAL_BUCKET_UPLOADS", "1")
        monkeypatch.setenv("PORTAL_BUCKET_ROTATION_DAYS", "1")
        assert main(["--limit", "1"]) == 0
        reference = client.post(finish, json={}, headers=user).json()["reference"]
        response = client.post("/api/verification", json=scan(client, user, face=reference, id_card=reference),
                               headers=user)
        assert response.status_code == 201, response.text
        reviewed = client.get(f"/api/admin/verifications/{response.json()['id']}/media", headers=admin)
        assert base64.b64decode(reviewed.json()["face"].split(",")[1]) == raw
    finally:
        if object_key:
            transport.purge(object_key)
        transport.client.delete_bucket(Bucket=name)
