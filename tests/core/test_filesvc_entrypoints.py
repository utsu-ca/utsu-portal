import json
from types import SimpleNamespace

import pytest

from core.filesvc import maintenance, quota_maintenance, verify


class FakeBucket:
    def __init__(self, result):
        self.result = result

    def cleanup(self):
        return self.result


class FakeVerifier:
    def __init__(self, result):
        self.result = result

    def verify_requested(self, limit):
        self.limit = limit
        return self.result


def test_upload_cleanup_reports_counts_and_failure(monkeypatch, capsys):
    ctx = SimpleNamespace(services={"receipt_storage": SimpleNamespace(bucket=FakeBucket({"failed": 2}))})
    monkeypatch.setattr(maintenance, "create_app", lambda: SimpleNamespace(state=SimpleNamespace(ctx=ctx)))

    from core.services.uploads import bucket_files

    monkeypatch.setattr(bucket_files, "get_bucket_files", lambda _ctx: SimpleNamespace(cleanup=lambda: {"failed": 1}))
    monkeypatch.setattr("sys.argv", ["maintenance"])

    assert maintenance.main() == 1
    assert json.loads(capsys.readouterr().out) == {"files": {"failed": 1}, "receipts": {"failed": 2}}


def test_upload_cleanup_requires_a_configured_service(monkeypatch):
    ctx = SimpleNamespace(services={})
    monkeypatch.setattr(maintenance, "create_app", lambda: SimpleNamespace(state=SimpleNamespace(ctx=ctx)))
    monkeypatch.setattr("sys.argv", ["maintenance"])

    from core.services.uploads import bucket_files

    monkeypatch.setattr(bucket_files, "get_bucket_files", lambda _ctx: None)
    with pytest.raises(RuntimeError, match="bucket cleanup"):
        maintenance.main()


def test_upload_verifier_respects_limit_and_exit_status(monkeypatch, capsys):
    generic = FakeVerifier({"failed": 0, "retrying": 1})
    ctx = SimpleNamespace(
        services={"receipt_storage": SimpleNamespace(bucket=SimpleNamespace())}
    )
    import core

    monkeypatch.setattr(core, "create_app", lambda: SimpleNamespace(state=SimpleNamespace(ctx=ctx)))

    from core.services.uploads import bucket_files

    monkeypatch.setattr(bucket_files, "get_bucket_files", lambda _ctx: generic)
    monkeypatch.setattr(ctx.services["receipt_storage"].bucket, "verify_requested", lambda limit: {"failed": 0, "retrying": 0}, raising=False)

    class ReceiptStorage:
        bucket = SimpleNamespace()

        def verify_requested(self, limit):
            return {"failed": 0, "retrying": 0}

    ctx.services["receipt_storage"] = SimpleNamespace(bucket=SimpleNamespace(), verify_requested=ReceiptStorage().verify_requested)

    monkeypatch.setattr("sys.argv", ["verify"])
    assert verify.main(["--limit", "25"]) == 1
    assert generic.limit == 25
    assert json.loads(capsys.readouterr().out)["files"] == {"failed": 0, "retrying": 1}


def test_upload_verifier_interval_validates_and_loops(monkeypatch, capsys):
    with pytest.raises(SystemExit):
        verify.main(["--interval", "-1"])

    calls = 0

    class FlakyVerifier:
        def verify_requested(self, limit):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("transient")
            return {"failed": 0, "retrying": 0}

    ctx = SimpleNamespace(services={})
    import core

    monkeypatch.setattr(core, "create_app", lambda: SimpleNamespace(state=SimpleNamespace(ctx=ctx)))
    from core.services.uploads import bucket_files

    monkeypatch.setattr(bucket_files, "get_bucket_files", lambda _ctx: FlakyVerifier())

    def stop_after_two(_seconds):
        if calls >= 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(verify.time, "sleep", stop_after_two)
    with pytest.raises(KeyboardInterrupt):
        verify.main(["--interval", "2"])

    captured = capsys.readouterr()
    assert calls == 2
    assert "transient" in captured.err
    assert json.loads(captured.out) == {"files": {"failed": 0, "retrying": 0}}


def test_quota_reconciliation_validates_owner_and_scope(monkeypatch, capsys):
    ctx = SimpleNamespace(upload_quotas=SimpleNamespace(reconcile=lambda owner, scope: {"owner": owner, "scope": scope}))
    monkeypatch.setattr(quota_maintenance, "create_app", lambda: SimpleNamespace(state=SimpleNamespace(ctx=ctx)))

    assert quota_maintenance._run(["--reconcile-owner", "user:abc", "--quota-scope", "auth"]) == 0
    assert json.loads(capsys.readouterr().out) == {"owner": "user:abc", "scope": "auth"}

    with pytest.raises(SystemExit):
        quota_maintenance._run(["--reconcile-owner", "unknown", "--quota-scope", "all"])
