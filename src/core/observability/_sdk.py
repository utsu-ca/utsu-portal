"""OTel dependencies are loaded only by explicitly enabled processes."""
from __future__ import annotations

import atexit
import logging
import os
import time
from contextlib import contextmanager
from typing import Generator
from uuid import uuid4

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind, StatusCode

from . import JSONFormatter, OperationResult, log, safe_fields


class SafeOTLPHandler(logging.Handler):
    def __init__(self, provider: LoggerProvider) -> None:
        super().__init__()
        self.target = LoggingHandler(logger_provider=provider)

    def emit(self, record: logging.LogRecord) -> None:
        # Do not let LoggingHandler forward arbitrary LogRecord extras or traceback text.
        fields = safe_fields(record)
        clean = logging.LogRecord(record.name, record.levelno, "", 0, fields.pop("message"), (), None)
        clean.created = record.created
        clean.__dict__.update(fields)
        self.target.emit(clean)


class Telemetry:
    def __init__(self, service_name: str) -> None:
        self.identity = {
            "service.name": os.getenv("OTEL_SERVICE_NAME", service_name),
            "service.version": os.getenv("PORTAL_COMMIT") or "development",
            "deployment.environment": os.getenv("PORTAL_ENVIRONMENT", "local"),
            "service.instance.id": uuid4().hex,
        }
        # Do not export SDK-detected host/process/command metadata or arbitrary resource attributes.
        resource = Resource(self.identity)
        self.traces = TracerProvider(resource=resource, shutdown_on_exit=False)
        self.traces.add_span_processor(BatchSpanProcessor(
            OTLPSpanExporter(timeout=2), max_queue_size=2048, max_export_batch_size=256,
            schedule_delay_millis=1000,
        ))
        self.logs = LoggerProvider(resource=resource, shutdown_on_exit=False)
        self.logs.add_log_record_processor(BatchLogRecordProcessor(
            OTLPLogExporter(timeout=2), max_queue_size=2048, max_export_batch_size=256,
            schedule_delay_millis=1000,
        ))
        self.metrics = MeterProvider(resource=resource, shutdown_on_exit=False, metric_readers=[
            PeriodicExportingMetricReader(
                OTLPMetricExporter(timeout=2),
                export_interval_millis=int(os.getenv("OTEL_METRIC_EXPORT_INTERVAL", "5000")),
                export_timeout_millis=3000,
            ),
        ])
        self.tracer = self.traces.get_tracer("utsu.core")
        meter = self.metrics.get_meter("utsu.core")
        self.requests = meter.create_counter("portal.http.requests", unit="{request}")
        self.request_duration = meter.create_histogram("portal.http.duration", unit="s")
        self.operations = meter.create_counter("portal.operations", unit="{operation}")
        self.operation_duration = meter.create_histogram("portal.operation.duration", unit="s")
        self.worker_success = meter.create_gauge("portal.worker.last_success", unit="s")
        atexit.register(self.shutdown)

    @staticmethod
    def trace_fields() -> dict[str, str]:
        context = trace.get_current_span().get_span_context()
        if not context.is_valid:
            return {}
        return {"trace.id": f"{context.trace_id:032x}", "span.id": f"{context.span_id:016x}"}

    def configure_logging(self) -> None:
        # A global provider can activate framework-native tracing that exports raw URLs.
        # Only our explicitly instrumented boundaries use these private providers.
        console = logging.StreamHandler()
        console.setFormatter(JSONFormatter())
        root = logging.getLogger()
        root.handlers = [console, SafeOTLPHandler(self.logs)]
        root.setLevel(os.getenv("PORTAL_LOG_LEVEL", "INFO"))
        for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
            logger = logging.getLogger(name)
            logger.handlers.clear()
            logger.propagate = True
        # Exporter failures must remain visible on stderr, never recursively exported.
        for name in ("opentelemetry", "urllib3"):
            logger = logging.getLogger(name)
            logger.handlers = [console]
            logger.propagate = False

    @contextmanager
    def operation(self, action: str, result: OperationResult) -> Generator[None, None, None]:
        with self.tracer.start_as_current_span(
            action, kind=SpanKind.CLIENT if action == "http.client" else SpanKind.INTERNAL,
            record_exception=False, set_status_on_exception=False,
        ) as span:
            started = time.perf_counter()
            outcome = "failure"
            try:
                yield
                outcome = "failure" if result.failed else "success"
            except Exception as exc:
                span.set_attribute("error.type", type(exc).__name__)
                span.set_status(StatusCode.ERROR)
                raise
            finally:
                attributes = {"event.action": action, "event.outcome": outcome}
                if outcome == "failure":
                    span.set_status(StatusCode.ERROR)
                self.operations.add(1, attributes)
                self.operation_duration.record(time.perf_counter() - started, attributes)
                if outcome == "success" and action.startswith("worker."):
                    self.worker_success.set(time.time(), {"event.action": action})
                log.log(logging.INFO if outcome == "success" else logging.ERROR,
                        "operation", extra={"event_action": action, "event_outcome": outcome})

    def flush(self) -> None:
        for provider in (self.traces, self.logs, self.metrics):
            if not provider.force_flush(timeout_millis=3000):
                logging.getLogger("opentelemetry").error("telemetry flush timed out")

    def shutdown(self) -> None:
        self.traces.shutdown()
        self.logs.shutdown()
        self.metrics.shutdown()
