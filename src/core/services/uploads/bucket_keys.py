"""Coordinated rotation of upload encryption keys under a stable root key."""
from __future__ import annotations

import base64
import hashlib
import time
from typing import Callable

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ...dbstore import Store

COLLECTION = "bucket_keyrings"
GRANT_GRACE = 900


def public_key(key: rsa.RSAPrivateKey) -> str:
    return base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )).decode("ascii")


def key_id(key: rsa.RSAPrivateKey) -> str:
    return hashlib.sha256(public_key(key).encode("ascii")).hexdigest()


class BucketKeys:
    def __init__(self, store: Store, root: rsa.RSAPrivateKey, interval: int, now: Callable[[], int]):
        self.store, self.root, self.interval, self.now = store, root, interval, now
        self.root_id = key_id(root)
        der = root.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                 serialization.NoEncryption())
        secret = HKDF(hashes.SHA256(), 32, None, b"utsu-bucket-keyring-v1").derive(der)
        self.cipher = Fernet(base64.urlsafe_b64encode(secret))

    def _open(self, entry: dict) -> rsa.RSAPrivateKey:
        if entry["id"] == self.root_id:
            return self.root
        try:
            pem = self.cipher.decrypt(entry["private"].encode("ascii"))
            key = serialization.load_pem_private_key(pem, password=None)
        except (InvalidToken, ValueError, TypeError, KeyError) as exc:
            raise RuntimeError("bucket keyring cannot be decrypted with the configured root key") from exc
        if not isinstance(key, rsa.RSAPrivateKey) or key_id(key) != entry["id"]:
            raise RuntimeError("bucket keyring contains an invalid key")
        return key

    def _ring(self, rotate: bool) -> dict:
        for attempt in range(10):
            now = self.now()
            ring = self.store.get(COLLECTION, self.root_id)
            if ring is None:
                initial = {"id": self.root_id, "keys": [{"id": self.root_id, "created": now}]}
                if self.store.create(COLLECTION, self.root_id, initial):
                    continue
            elif not rotate or now - ring["keys"][-1]["created"] < self.interval:
                return ring
            else:
                key = rsa.generate_private_key(public_exponent=65537, key_size=self.root.key_size)
                pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption())
                keys = [*ring["keys"][:-1], {**ring["keys"][-1], "retired": now},
                        {"id": key_id(key), "created": now, "private": self.cipher.encrypt(pem).decode("ascii")}]
                if self.store.replace(COLLECTION, self.root_id, {**ring, "keys": keys}, ring.get("_rev", 0)):
                    continue
            time.sleep(min(0.002 * 2 ** attempt, 0.05))
        raise RuntimeError("bucket key rotation is too contended")

    def current(self) -> rsa.RSAPrivateKey:
        return self._open(self._ring(True)["keys"][-1])

    def for_grant(self, identifier: str) -> rsa.RSAPrivateKey | None:
        ring = self._ring(True)
        for entry in ring["keys"]:
            if entry["id"] == identifier:
                if entry.get("retired", self.now()) + GRANT_GRACE < self.now():
                    return None
                return self._open(entry)
        return None

    def for_read(self, identifier: str) -> rsa.RSAPrivateKey | None:
        if identifier == self.root_id:
            return self.root
        ring = self.store.get(COLLECTION, self.root_id)
        if ring is None:
            return None
        for entry in ring["keys"]:
            if entry["id"] == identifier:
                return self._open(entry)
        return None
