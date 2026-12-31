import atexit
import io
import json
import logging
import os
import subprocess
import sys
from contextlib import ExitStack
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import observability


def test_telemetry_disabled_does_not_import_sdk():
    result = subprocess.run(
        [sys.executable, "-c",
         "import sys; from core.observability import setup_observability, operation; "
         "setup_observability(); "
         "assert 'core.observability._sdk' not in sys.modules; "
         "assert 'opentelemetry.sdk' not in sys.modules"],
        env={**os.environ, "PORTAL_TELEMETRY_ENABLED": "0", "PYTHONPATH": os.pathsep.join(sys.path)},
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_telemetry_stdout_mode_does_not_import_sdk():
    result = subprocess.run(
        [sys.executable, "-c",
         "import sys; from core.observability import setup_observability; "
         "setup_observability(); "
         "assert 'core.observability._sdk' not in sys.modules; "
         "assert 'opentelemetry.sdk' not in sys.modules"],
        env={**os.environ, "PORTAL_TELEMETRY_ENABLED": "1", "PORTAL_TELEMETRY_MODE": "stdout",
             "PYTHONPATH": os.pathsep.join(sys.path)},
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_telemetry_invalid_mode_fails_closed(monkeypatch):
    monkeypatch.setenv("PORTAL_TELEMETRY_ENABLED", "1")
    monkeypatch.setenv("PORTAL_TELEMETRY_MODE", "invalid-mode")
    with pytest.raises(ValueError, match="PORTAL_TELEMETRY_MODE"):
        observability.setup_observability()


def test_telemetry_flush_mode_flushes_after_request(telemetry, monkeypatch):
    runtime, _, _, _ = telemetry
    flushed = []
    monkeypatch.setattr(runtime, "flush", lambda: flushed.append(True))
    monkeypatch.setattr(observability, "_mode", "flush")

    app = FastAPI()

    @app.get("/ping")
    def ping():
        return {"ok": True}

    observability.instrument_fastapi(app)
    assert TestClient(app).get("/ping").status_code == 200
    assert flushed == [True]


def test_unstructured_logs_do_not_export_messages_exceptions_or_extras():
    try:
        raise ValueError("private-banking-value")
    except ValueError:
        record = logging.LogRecord("core.mail", logging.ERROR, "/private/path", 1,
                                   "email=%s", ("person@example.test",), sys.exc_info())
    record.extra_fields = {"trace.id": "forged", "banking": "private"}
    record.event_action = "mail.send"
    fields = json.loads(observability.JSONFormatter().format(record))
    encoded = json.dumps(fields)
    assert "private" not in encoded
    assert "person@" not in encoded
    assert "forged" not in encoded
    assert fields["error.type"] == "ValueError"
    assert fields["event.action"] == "application.log"


@pytest.fixture
def telemetry(monkeypatch):
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk._logs.export import InMemoryLogExporter
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from core.observability import _sdk

    spans, logs, metrics = InMemorySpanExporter(), InMemoryLogExporter(), InMemoryMetricReader()
    monkeypatch.setattr(_sdk, "OTLPSpanExporter", lambda **kwargs: spans)
    monkeypatch.setattr(_sdk, "OTLPLogExporter", lambda **kwargs: logs)
    monkeypatch.setattr(_sdk, "OTLPMetricExporter", lambda **kwargs: None)
    monkeypatch.setattr(_sdk, "PeriodicExportingMetricReader", lambda *a, **kw: metrics)
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", "parentbased_always_on")
    runtime = _sdk.Telemetry("test-service")
    monkeypatch.setattr(observability, "_runtime", runtime)
    handler = _sdk.SafeOTLPHandler(runtime.logs)
    observability.log.addHandler(handler)
    old_level = observability.log.level
    observability.log.setLevel(logging.INFO)
    yield runtime, spans, logs, metrics
    observability.log.removeHandler(handler)
    observability.log.setLevel(old_level)
    atexit.unregister(runtime.shutdown)
    runtime.shutdown()


def test_request_storage_log_trace_metrics_and_privacy(telemetry, tmp_path):
    from opentelemetry.trace import SpanKind
    runtime, spans, logs, metrics = telemetry
    app = FastAPI()

    @app.post("/uploads/{upload_id}")
    def upload(upload_id: str):
        with observability.operation("storage.upload"):
            (tmp_path / upload_id).write_bytes(b"private-file-content")
        return {"ok": True}

    observability.instrument_fastapi(app)
    observability.instrument_fastapi(app)
    trace_id = "12345678901234567890123456789012"
    with TestClient(app) as client:
        response = client.post(
            "/uploads/private-file-name?token=private-query",
            headers={"traceparent": f"00-{trace_id}-1234567890123456-01",
                     "Authorization": "Bearer private-token",
                     "tracestate": "vendor=private-tracestate",
                     "baggage": "secret=private-baggage"},
            json={"banking": "private-body"},
        )
    assert response.status_code == 200
    runtime.flush()
    finished = spans.get_finished_spans()
    servers = [span for span in finished if span.kind == SpanKind.SERVER]
    assert len(servers) == 1
    assert servers[0].name == "POST /uploads/{upload_id}"
    assert f"{servers[0].context.trace_id:032x}" == trace_id
    child = next(span for span in finished if span.name == "storage.upload")
    assert child.parent.span_id == servers[0].context.span_id
    log_records = [entry.log_record for entry in logs.get_finished_logs()]
    assert {record.attributes["event.action"] for record in log_records} >= {"storage.upload", "http.request"}
    assert all(f"{record.trace_id:032x}" == trace_id for record in log_records)
    metric_data = metrics.get_metrics_data()
    instruments = [metric for resource in metric_data.resource_metrics
                   for scope in resource.scope_metrics for metric in scope.metrics]
    assert {metric.name for metric in instruments} >= {"portal.http.requests", "portal.http.duration"}
    payload = repr([(span.name, dict(span.attributes), span.events, span.context.trace_state) for span in finished])
    payload += repr([(record.body, dict(record.attributes)) for record in log_records])
    payload += repr([[dict(point.attributes) for point in metric.data.data_points] for metric in instruments])
    assert "private-" not in payload


def test_operation_failure_preserves_exception_without_recording_its_text(telemetry):
    runtime, spans, logs, _ = telemetry
    with pytest.raises(ValueError, match="private-secret"):
        with observability.operation("storage.upload"):
            raise ValueError("private-secret")
    runtime.flush()
    span = spans.get_finished_spans()[0]
    assert span.status.is_ok is False
    assert span.attributes["error.type"] == "ValueError"
    assert not span.events
    record = logs.get_finished_logs()[0].log_record
    assert record.attributes["event.outcome"] == "failure"
    assert "private-secret" not in repr(dict(record.attributes))
    assert "private-secret" not in str(record.body)


def test_unknown_routes_health_and_unhandled_errors_are_safe(telemetry):
    runtime, spans, _, metrics = telemetry
    app = FastAPI()

    @app.get("/fail/{key}")
    def fail(key: str):
        raise ValueError(f"private-value-{key}")

    @app.get("/healthz")
    def health():
        return {"ok": True}

    observability.instrument_fastapi(app)
    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/private-unknown-route").status_code == 404
        assert client.get("/fail/private-key").status_code == 500
    runtime.flush()
    finished = spans.get_finished_spans()
    assert {span.name for span in finished} == {"GET unmatched", "GET /fail/{key}"}
    failed = next(span for span in finished if span.name == "GET /fail/{key}")
    assert failed.status.is_ok is False
    assert not failed.events
    assert "private-" not in repr([(span.name, dict(span.attributes)) for span in finished])


def test_setup_is_idempotent_and_worker_nonzero_is_failure(telemetry, monkeypatch):
    runtime, spans, logs, _ = telemetry
    monkeypatch.setenv("PORTAL_TELEMETRY_ENABLED", "1")
    observability.setup_observability("different-service")
    assert observability._runtime is runtime
    with observability.operation("worker.receipts") as result:
        result.failed = True
    runtime.flush()
    assert spans.get_finished_spans()[0].status.is_ok is False
    assert logs.get_finished_logs()[0].log_record.attributes["event.outcome"] == "failure"


def test_split_auth_http_propagates_only_traceparent_without_capturing_urls(telemetry):
    from core.access.identity import http_fetch

    runtime, spans, _, _ = telemetry
    with patch("core.access.identity.urllib.request.urlopen", return_value=io.BytesIO(b'{"ok":true}')) as urlopen:
        with observability.operation("http.request"):
            assert http_fetch("https://auth.example.test", "private-token")("/accounts/private-user", None) == {"ok": True}
    request = urlopen.call_args.args[0]
    headers = {key.lower(): value for key, value in request.header_items()}
    runtime.flush()
    finished = spans.get_finished_spans()
    child = next(span for span in finished if span.name == "http.client")
    parent = next(span for span in finished if span.name == "http.request")
    assert headers["traceparent"] == f"00-{child.context.trace_id:032x}-{child.context.span_id:016x}-01"
    assert "baggage" not in headers and "tracestate" not in headers
    assert child.parent.span_id == parent.context.span_id
    assert "private-" not in repr([(span.name, dict(span.attributes)) for span in finished])


def test_safe_otlp_handler_drops_arbitrary_record_attributes(telemetry):
    from core.observability._sdk import SafeOTLPHandler

    runtime, _, logs, _ = telemetry
    record = logging.LogRecord("thirdparty", logging.ERROR, "/private-path", 1,
                               "private-message", (), None)
    record.password = "private-password"
    SafeOTLPHandler(runtime.logs).emit(record)
    runtime.flush()
    exported = logs.get_finished_logs()[0].log_record
    assert "private-" not in str(exported.body) + repr(dict(exported.attributes))


def test_real_logging_setup_does_not_activate_native_framework_tracing(telemetry):
    from opentelemetry.trace import SpanKind

    runtime, spans, _, _ = telemetry
    names = ("", "uvicorn", "uvicorn.error", "uvicorn.access", "opentelemetry", "urllib3")
    with ExitStack() as stack:
        for name in names:
            logger = logging.getLogger(name)
            for attribute in ("handlers", "level", "propagate"):
                stack.enter_context(patch.object(logger, attribute, getattr(logger, attribute)))
        runtime.configure_logging()
        app = FastAPI()

        @app.get("/items/{key}")
        def item(key: str):
            return {"ok": True}

        observability.instrument_fastapi(app)
        with TestClient(app) as client:
            assert client.get("/items/private-key?token=private-token").status_code == 200
        runtime.flush()
    finished = spans.get_finished_spans()
    assert len(finished) == 1
    assert finished[0].kind == SpanKind.SERVER
    assert finished[0].name == "GET /items/{key}"
    assert "private-" not in repr(dict(finished[0].attributes))


def test_shared_bootstrap_instruments_real_portal_requests(telemetry):
    from opentelemetry.trace import SpanKind
    from core import create_app
    from core.mail.live import OutboxMailer
    from core.settings import Settings

    runtime, spans, _, _ = telemetry
    app = create_app(Settings(secret="synthetic-bootstrap-key-for-tests", api_only=True), mailer=OutboxMailer())
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/api/version").status_code == 200
    runtime.flush()
    servers = [span for span in spans.get_finished_spans() if span.kind == SpanKind.SERVER]
    assert len(servers) == 1
    assert servers[0].name == "GET /api/version"
