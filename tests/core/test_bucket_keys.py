from concurrent.futures import ThreadPoolExecutor

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from core.services.uploads.bucket_keys import BucketKeys, COLLECTION, key_id
from core.settings import Settings
from core.dbstore import MemoryStore, SQLiteStore


def test_concurrent_rotations_keep_one_active_key_and_seal_private_keys():
    root = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    store = MemoryStore()
    clock = [1000]
    keyring = BucketKeys(store, root, 86400, lambda: clock[0])
    assert key_id(keyring.current()) == key_id(root)
    clock[0] += 86400
    with ThreadPoolExecutor(max_workers=4) as executor:
        identifiers = list(executor.map(lambda _: key_id(keyring.current()), range(4)))
    assert len(set(identifiers)) == 1
    record = store.get(COLLECTION, key_id(root))
    assert len(record["keys"]) == 2
    assert "PRIVATE KEY" not in str(record)
    assert key_id(keyring.for_read(identifiers[0])) == identifiers[0]
    assert key_id(keyring.for_grant(key_id(root))) == key_id(root)
    clock[0] += 901
    assert keyring.for_grant(key_id(root)) is None
    assert key_id(keyring.for_read(key_id(root))) == key_id(root)


def test_corrupt_encrypted_key_fails_closed():
    root = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    store = MemoryStore()
    clock = [1000]
    keys = BucketKeys(store, root, 1, lambda: clock[0])
    keys.current()
    clock[0] += 1
    identifier = key_id(keys.current())
    record = store.get(COLLECTION, key_id(root))
    record["keys"][-1]["private"] = "invalid"
    assert store.replace(COLLECTION, key_id(root), record, record["_rev"])
    with pytest.raises(RuntimeError, match="cannot be decrypted"):
        keys.for_read(identifier)


def test_rotation_is_shared_across_store_instances(tmp_path):
    root = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    path = str(tmp_path / "keyring.sqlite")
    clock = [1000]
    rings = [BucketKeys(SQLiteStore(path), root, 86400, lambda: clock[0]) for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert len(set(executor.map(lambda ring: key_id(ring.current()), rings))) == 1
    clock[0] += 86400
    with ThreadPoolExecutor(max_workers=2) as executor:
        identifiers = list(executor.map(lambda ring: key_id(ring.current()), rings))
    assert len(set(identifiers)) == 1
    reopened = BucketKeys(SQLiteStore(path), root, 86400, lambda: clock[0])
    assert key_id(reopened.for_read(identifiers[0])) == identifiers[0]


def test_rotation_intervals_load_from_environment(monkeypatch):
    monkeypatch.setenv("PORTAL_SECRET", "s" * 40)
    monkeypatch.setenv("PORTAL_BUCKET_ROTATION_DAYS", "90")
    monkeypatch.setenv("PORTAL_RECEIPT_BUCKET_ROTATION_DAYS", "60")
    settings = Settings.from_env()
    assert settings.bucket_rotation_days == 90
    assert settings.receipt_bucket_rotation_days == 60
