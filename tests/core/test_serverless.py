from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from core import bootstrap, create_app
from core.dbstore.memory import MemoryStore
from core.settings import Settings


def _rsa_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def _serverless_settings(**overrides) -> Settings:
    base = {
        "secret": "s" * 32,
        "serverless": True,
        "store": "firestore",
        "redis_url": "redis://127.0.0.1:6379/0",
        "seed_forms": False,
        "backfill_quotas_on_start": False,
        "check_accounts_on_start": False,
    }
    base.update(overrides)
    return Settings(**base)


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"store": "memory"}, "PORTAL_STORE"),
        ({"store": "sqlite:/tmp/local.db"}, "PORTAL_STORE"),
        ({"quota_store": "sqlite:/tmp/quota.db"}, "PORTAL_QUOTA_STORE"),
        ({"redis_url": None}, "PORTAL_REDIS_URL"),
        ({"dev_admin": True}, "PORTAL_DEV_ADMIN"),
    ],
)
def test_serverless_mode_rejects_ephemeral_or_local_settings(overrides, match):
    with pytest.raises(ValueError, match=match):
        create_app(_serverless_settings(**overrides), store=MemoryStore())


def test_serverless_sso_skips_ephemeral_key_and_fails_closed_on_client_registration():
    app = create_app(_serverless_settings(), store=MemoryStore())
    sso = app.state.ctx.services["sso"]
    assert sso.key is None
    assert sso.jwk is None
    assert TestClient(app).get("/sso/jwks").json() == {"keys": []}
    with pytest.raises(RuntimeError, match="PORTAL_SSO_KEY"):
        sso.register_client("zoom", "secret", ("https://example.test/callback",))


def test_serverless_sso_with_key_registers_client_and_publishes_jwk():
    app = create_app(_serverless_settings(sso_key_pem=_rsa_pem()), store=MemoryStore())
    sso = app.state.ctx.services["sso"]
    sso.register_client("zoom", "secret", ("https://example.test/callback",))
    keys = TestClient(app).get("/sso/jwks").json()["keys"]
    assert len(keys) == 1 and keys[0]["kid"] == sso.jwk["kid"]


def test_branding_skips_mkdir_when_existing_or_disabled(monkeypatch, tmp_path):
    missing = tmp_path / "missing-branding"
    orig_mkdir = Path.mkdir

    def forbid_missing(self, *args, **kwargs):
        if self == missing or str(self).endswith("branding"):
            raise AssertionError(f"unexpected mkdir for {self}")
        return orig_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", forbid_missing)

    app_disabled = create_app(Settings(secret="s" * 32, serve_branding=False, branding_dir=str(missing)))
    assert TestClient(app_disabled).get("/branding/theme.json").status_code == 404

    app_bundled = create_app(Settings(secret="s" * 32))
    assert TestClient(app_bundled).get("/branding/theme.json").status_code == 200


def test_startup_tasks_can_be_deferred_and_run_via_run_init(monkeypatch):
    calls = []
    monkeypatch.setattr(bootstrap, "check_accounts", lambda store, now: calls.append("accounts"))
    monkeypatch.setattr(bootstrap, "seed_forms", lambda ctx: calls.append("forms"))

    store = MemoryStore()
    store.put("roster_meta", "current", {"id": "current", "session": "Fall 2026"})
    app = create_app(
        Settings(
            secret="s" * 32,
            seed_forms=False,
            backfill_quotas_on_start=False,
            check_accounts_on_start=False,
        ),
        store=store,
    )
    assert calls == []

    result = bootstrap.run_init(app.state.ctx, seed=True)
    assert result == {"accounts_checked": True, "quotas_backfilled": True, "forms_seeded": True}
    assert calls == ["accounts", "forms"]


def test_settings_from_env_parses_serverless_flags(monkeypatch):
    monkeypatch.setenv("PORTAL_SECRET", "s" * 32)
    monkeypatch.setenv("PORTAL_SERVERLESS", "1")
    monkeypatch.setenv("PORTAL_SEED_FORMS", "0")
    monkeypatch.setenv("PORTAL_BACKFILL_QUOTAS_ON_START", "0")
    monkeypatch.setenv("PORTAL_CHECK_ACCOUNTS_ON_START", "0")
    monkeypatch.setenv("PORTAL_SERVE_BRANDING", "0")

    s = Settings.from_env()
    assert s.serverless is True
    assert s.seed_forms is False
    assert s.backfill_quotas_on_start is False
    assert s.check_accounts_on_start is False
    assert s.serve_branding is False


def test_bootstrap_main_init_runs_without_ui_or_double_seeding(monkeypatch, capsys):
    calls = []
    monkeypatch.setenv("PORTAL_SECRET", "s" * 32)
    monkeypatch.setattr(bootstrap, "check_accounts", lambda store, now: calls.append("accounts"))
    monkeypatch.setattr(bootstrap, "seed_forms", lambda ctx: calls.append("forms"))

    rc = bootstrap.main(["init"])
    assert rc == 0
    assert calls == ["forms"]
    assert '"forms_seeded": true' in capsys.readouterr().out


def test_serverless_anchor_dispatch_defaults_to_defer_and_sweeps():
    from types import SimpleNamespace
    from core.audit.anchor import AnchorProvider
    from core.services.anchors import AnchorRuntime

    calls = []

    class RemoteStub(AnchorProvider):
        name = "stub"
        enabled = True
        remote = True

        def submit(self, digest, meta):
            calls.append(digest)
            return {"status": "submitted", "ref": "stub:1"}

    store = MemoryStore()
    runtime = AnchorRuntime(store, RemoteStub(), SimpleNamespace(record=lambda *a, **kw: None), lambda: 100,
                            dispatch="defer")
    digest = "a" * 64
    aid = runtime.submit("agm", "tally", digest)
    assert calls == []
    assert runtime.status("agm", aid)["status"] == "pending"
    assert calls == []
    assert runtime.sweep() == 1
    assert calls == [digest]
    assert runtime.status("agm", aid)["status"] == "submitted"


def test_anchor_runtime_rejects_unknown_dispatch_mode():
    from types import SimpleNamespace
    from core.audit.anchor import NullProvider
    from core.services.anchors import AnchorRuntime

    with pytest.raises(ValueError, match="unknown anchor dispatch mode"):
        AnchorRuntime(MemoryStore(), NullProvider(), SimpleNamespace(record=lambda *a, **kw: None), lambda: 1,
                      dispatch="bogus")


def test_mailsvc_serverless_requires_shared_database(monkeypatch):
    from core.mailsvc.service import create_mail_app

    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValueError, match="DATABASE_URL"):
        create_mail_app(_serverless_settings(), store=MemoryStore())
    with pytest.raises(ValueError, match="DATABASE_URL"):
        create_mail_app(_serverless_settings(), store=MemoryStore(), db_url="sqlite:///./emails.db")

