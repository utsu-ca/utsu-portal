"""Opt-in, privacy-preserving telemetry. Importing this module needs no OTel SDK."""
from __future__ import annotations

import json
import logging
import os
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import wraps
from threading import Lock
from typing import TYPE_CHECKING, Callable, Generator, ParamSpec, TypeVar

from fastapi import FastAPI
from starlette.types import ASGIApp, Message, Receive, Scope, Send

if TYPE_CHECKING:
    from ._sdk import Telemetry

_runtime: Telemetry | None = None
_mode: str = "batch"
_TELEMETRY_MODES = frozenset({"batch", "flush", "stdout"})
_lock = Lock()
P = ParamSpec("P")
R = TypeVar("R")
log = logging.getLogger("core.telemetry")
_ACTIONS = frozenset({
    "http.request", "http.client", "db.get", "db.put", "db.delete", "db.create", "db.replace",
    "db.list", "db.page", "storage.upload", "storage.download", "storage.delete", "storage.exists",
    "storage.sign", "mail.send", "worker.audit", "worker.receipts",
})


def safe_fields(record: logging.LogRecord) -> dict[str, str | int]:
    """Unstructured messages/exceptions can contain secrets; never export their text."""
    action = getattr(record, "event_action", None)
    event_action = action if isinstance(action, str) and record.name == log.name and action in _ACTIONS \
        else "application.log"
    trusted = event_action != "application.log"
    fields: dict[str, str | int] = {
        "@timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
        "log.level": record.levelname,
        "log.logger": record.name,
        "code.function.name": record.funcName or "",
        "code.line.number": record.lineno,
        "event.action": event_action,
        "message": "Operation completed" if trusted else "Application log (message omitted)",
    }
    if trusted:
        outcome = getattr(record, "event_outcome", "")
        fields["event.outcome"] = outcome if outcome in {"success", "failure"} else "unknown"
        if outcome == "failure":
            fields["message"] = "Operation failed"
    if record.exc_info and record.exc_info[0]:
        fields["error.type"] = record.exc_info[0].__name__
    if _runtime is not None:
        fields.update(_runtime.identity)
        fields.update(_runtime.trace_fields())
    return fields


class JSONFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(safe_fields(record))


def _configure_stdout_logging() -> None:
    console = logging.StreamHandler()
    console.setFormatter(JSONFormatter())
    root = logging.getLogger()
    root.handlers = [console]
    root.setLevel(os.getenv("PORTAL_LOG_LEVEL", "INFO"))
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True


def setup_observability(service_name: str = "utsu-portal") -> None:
    """Initialize once per process when PORTAL_TELEMETRY_ENABLED=1.

    PORTAL_TELEMETRY_MODE selects the export strategy:
    - batch (default): background OTLP batch processors (best for long-lived monoliths)
    - flush: force_flush OTLP providers at the end of each HTTP request (CPU-throttled containers)
    - stdout: structured JSON logs to stdout only, with no OTel SDK import or background threads
    """
    global _runtime, _mode
    if os.getenv("PORTAL_TELEMETRY_ENABLED", "0") != "1":
        return
    mode = (os.getenv("PORTAL_TELEMETRY_MODE", "batch") or "batch").strip().lower()
    if mode not in _TELEMETRY_MODES:
        raise ValueError(f"unknown PORTAL_TELEMETRY_MODE {mode!r}; expected one of {sorted(_TELEMETRY_MODES)}")
    with _lock:
        _mode = mode
        if mode == "stdout":
            _configure_stdout_logging()
            return
        if _runtime is not None:
            return
        from ._sdk import Telemetry

        _runtime = Telemetry(service_name)
        _runtime.configure_logging()


def flush_telemetry() -> None:
    if _runtime is not None:
        _runtime.flush()


@dataclass
class OperationResult:
    failed: bool = False


@contextmanager
def operation(action: str) -> Generator[OperationResult, None, None]:
    """Measure a fixed operation name; never capture arguments, results or exception text."""
    if action not in _ACTIONS:
        raise ValueError("unknown telemetry operation")
    result = OperationResult()
    if _runtime is None:
        yield result
    else:
        with _runtime.operation(action, result):
            yield result


def observed(action: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorate(function: Callable[P, R]) -> Callable[P, R]:
        @wraps(function)
        def call(*args: P.args, **kwargs: P.kwargs) -> R:
            with operation(action):
                return function(*args, **kwargs)
        return call
    return decorate


def trace_headers() -> dict[str, str]:
    if _runtime is None:
        return {}
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

    carrier: dict[str, str] = {}
    TraceContextTextMapPropagator().inject(carrier)
    return carrier


def instrument_fastapi(app: FastAPI) -> None:
    if _runtime is not None and not getattr(app.state, "telemetry_instrumented", False):
        app.add_middleware(RequestTelemetryMiddleware)
        app.state.telemetry_instrumented = True


class RequestTelemetryMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        runtime = _runtime
        if runtime is None or scope["type"] != "http" or scope["path"] in {"/healthz", "/readyz"}:
            await self.app(scope, receive, send)
            return
        from opentelemetry.trace import SpanKind, StatusCode
        from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

        carrier = {
            key.decode("ascii"): value.decode("ascii", errors="ignore")
            for key, value in scope["headers"] if key == b"traceparent"
        }
        method = scope["method"] if scope["method"] in {
            "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "CONNECT", "TRACE"
        } else "OTHER"
        status = 500
        failed = False

        async def send_response(message: Message) -> None:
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
            except Exception as exc:
                failed = True
                span.set_attribute("error.type", type(exc).__name__)
                raise
            finally:
                route = getattr(scope.get("route"), "path", "unmatched")
                if not isinstance(route, str):
                    route = "unmatched"
                # Mounted static paths can contain user-chosen filenames.
                if route in {"/static", "/branding"}:
                    route += "/{path}"
                attributes = {"http.request.method": method, "http.route": route,
                              "http.response.status_code": status}
                span.update_name(f"{method} {route}")
                span.set_attributes(attributes)
                failed = failed or status >= 500
                if failed:
                    span.set_status(StatusCode.ERROR)
                runtime.requests.add(1, attributes)
                runtime.request_duration.record(perf_counter() - started, attributes)
                log.info("request", extra={"event_action": "http.request",
                                          "event_outcome": "failure" if failed else "success"})
                if _mode == "flush":
                    runtime.flush()
