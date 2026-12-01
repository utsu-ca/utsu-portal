"""Opt-in, privacy-preserving telemetry. Importing this module needs no OTel SDK."""
from __future__ import annotations

import json
import logging
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from threading import Lock
from typing import TYPE_CHECKING, Iterator

if TYPE_CHECKING:
    from ._sdk import Telemetry

_runtime: Telemetry | None = None
_lock = Lock()
log = logging.getLogger("core.telemetry")
_ACTIONS = frozenset({
    "http.request", "http.client", "db.get", "db.put", "db.delete", "db.create", "db.replace",
    "db.list", "db.page", "storage.upload", "storage.download", "storage.delete", "storage.exists",
    "storage.sign", "mail.send", "worker.audit", "worker.receipts",
})


def safe_fields(record: logging.LogRecord) -> dict[str, str | int]:
    """Unstructured messages/exceptions can contain secrets; never export their text."""
    action = getattr(record, "event_action", None)
    trusted = record.name == log.name and action in _ACTIONS
    fields: dict[str, str | int] = {
        "@timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
        "log.level": record.levelname,
        "log.logger": record.name,
        "event.action": action if trusted else "application.log",
        "message": "Operation completed" if trusted else "Application log (message omitted)",
    }
    if trusted:
        outcome = getattr(record, "event_outcome", "")
        fields["event.outcome"] = outcome if outcome in {"success", "failure"} else "unknown"
    if record.exc_info and record.exc_info[0]:
        fields["error.type"] = record.exc_info[0].__name__
    if _runtime is not None:
        fields.update(_runtime.identity)
        fields.update(_runtime.trace_fields())
    return fields


class JSONFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(safe_fields(record))


def setup_observability(service_name: str = "utsu-portal") -> None:
    """Initialize once per process when PORTAL_TELEMETRY_ENABLED=1."""
    global _runtime
    if os.getenv("PORTAL_TELEMETRY_ENABLED", "0") != "1":
        return
    with _lock:
        if _runtime is not None:
            return
        from ._sdk import Telemetry

        _runtime = Telemetry(service_name)
        _runtime.configure_logging()


def flush_telemetry() -> None:
    if _runtime is not None:
        _runtime.flush()


@contextmanager
def operation(action: str) -> Iterator[None]:
    """Measure a fixed operation name; never capture arguments, results or exception text."""
    if action not in _ACTIONS:
        raise ValueError("unknown telemetry operation")
    if _runtime is None:
        yield
    else:
        with _runtime.operation(action):
            yield


def instrument_fastapi(app) -> None:
    if _runtime is not None and not getattr(app.state, "telemetry_instrumented", False):
        app.add_middleware(RequestTelemetryMiddleware)
        app.state.telemetry_instrumented = True


class RequestTelemetryMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        runtime = _runtime
        if runtime is None or scope["type"] != "http" or scope["path"] in {"/healthz", "/readyz"}:
            await self.app(scope, receive, send)
            return
        from opentelemetry import trace
        from opentelemetry.trace import SpanKind, StatusCode
        from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

        carrier = {
            key.decode("ascii"): value.decode("ascii", errors="ignore")
            for key, value in scope["headers"] if key in {b"traceparent", b"tracestate"}
        }
        method = scope["method"] if scope["method"] in {
            "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "CONNECT", "TRACE"
        } else "OTHER"
        status = 500

        async def send_response(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        with runtime.tracer.start_as_current_span(
            method, context=TraceContextTextMapPropagator().extract(carrier),
            kind=SpanKind.SERVER, record_exception=False, set_status_on_exception=False,
        ) as span:
            from time import perf_counter

            started = perf_counter()
            try:
                await self.app(scope, receive, send_response)
            finally:
                route = getattr(scope.get("route"), "path", "unmatched")
                # Mounted static paths can contain user-chosen filenames.
                if route in {"/static", "/branding"}:
                    route += "/{path}"
                attributes = {"http.request.method": method, "http.route": route,
                              "http.response.status_code": status}
                span.update_name(f"{method} {route}")
                span.set_attributes(attributes)
                if status >= 500:
                    span.set_status(StatusCode.ERROR)
                runtime.requests.add(1, attributes)
                runtime.request_duration.record(perf_counter() - started, attributes)
                log.info("request", extra={"event_action": "http.request",
                                          "event_outcome": "failure" if status >= 500 else "success"})


def get_logger(module_name: str) -> logging.Logger:
    return logging.getLogger(module_name)
