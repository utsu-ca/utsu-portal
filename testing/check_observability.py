"""Synthetic local observability check; never uses portal accounts or application databases.

Run with PYTHONPATH=src and the observability extra plus httpx installed.
"""
from __future__ import annotations

import argparse
import io
import json
import logging
import os
import time
import urllib.parse
import urllib.request
from tempfile import TemporaryDirectory
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.crypto import Crypter, EncryptingStore
from core.filesvc import FileHandler, LocalFileStorage
from core.observability import flush_telemetry, instrument_fastapi, operation, setup_observability
from core.store import MemoryStore


def read_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=5) as response:
        return json.load(response)


def verify(trace_id: str, secret: str, elasticsearch: str, jaeger: str, prometheus: str) -> None:
    deadline = time.monotonic() + 45
    while True:
        query = urllib.parse.urlencode({"q": f"trace.id:{trace_id}", "size": 100})
        logs = read_json(f"{elasticsearch}/logs-portal-*/_search?{query}")
        traces = read_json(f"{jaeger}/api/traces?service=utsu-observability-check&limit=100")
        trace = next((item for item in traces["data"] if item["traceID"] == trace_id), None)
        hits = logs["hits"]["hits"]
        instance = hits[0]["_source"]["service"]["instance"]["id"] if hits else ""
        metrics = read_json(f"{prometheus}/api/v1/query?" + urllib.parse.urlencode({
            "query": 'portal_http_requests_total{service_instance_id="' + instance + '"}',
        }))
        actions = [item["_source"]["event"]["action"] for item in hits]
        if {"http.request", "storage.upload", "storage.download", "db.put", "mail.send"} <= set(actions) \
                and trace and metrics["data"]["result"]:
            break
        if time.monotonic() >= deadline:
            raise RuntimeError(f"missing telemetry: logs={len(hits)}, trace={bool(trace)}, "
                               f"metrics={bool(metrics['data']['result'])}")
        time.sleep(1)
    encoded = json.dumps({"logs": logs, "trace": trace, "metrics": metrics})
    if secret in encoded:
        raise AssertionError("synthetic private value leaked into telemetry")
    if actions.count("http.request") != 1 or "storage.upload" not in actions:
        raise AssertionError(f"missing or duplicate operation events: {actions}")
    if sum(float(item["value"][1]) for item in metrics["data"]["result"]) != 1:
        raise AssertionError("expected one metric observation for this process instance")
    servers = [span for span in trace["spans"] if span["operationName"].startswith("POST ")]
    if len(servers) != 1:
        raise AssertionError("expected exactly one server span")
    print(json.dumps({"ok": True, "trace_id": trace_id, "correlated_logs": len(hits),
                      "spans": len(trace["spans"]), "metrics": True}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--elasticsearch", default="http://127.0.0.1:9200")
    parser.add_argument("--jaeger", default="http://127.0.0.1:16686")
    parser.add_argument("--prometheus", default="http://127.0.0.1:9090")
    parser.add_argument("--emit-only", action="store_true", help="emit and time a request without querying backends")
    parser.add_argument("--max-request-seconds", type=float, default=1.0)
    args = parser.parse_args()
    os.environ["PORTAL_TELEMETRY_ENABLED"] = "1"
    os.environ["OTEL_SERVICE_NAME"] = "utsu-observability-check"
    os.environ["OTEL_TRACES_SAMPLER"] = "parentbased_always_on"
    setup_observability()
    trace_id, secret = uuid4().hex, "synthetic-private-" + uuid4().hex
    store = EncryptingStore(MemoryStore(), Crypter(None, "synthetic-key-not-for-real-data"))
    with TemporaryDirectory(prefix="portal-telemetry-") as directory:
        storage = FileHandler(LocalFileStorage(directory))
        app = FastAPI()

        @app.post("/observability-check/{key}")
        def check(key: str):
            storage.upload(io.BytesIO(secret.encode()), key)
            store.put("observability_check", key, {"value": secret})
            with storage.download(key) as content:
                assert content.read() == secret.encode()
            with operation("mail.send"):
                pass
            logging.getLogger("core.check").error("must omit %s", secret, extra={"private": secret})
            return {"ok": True}

        instrument_fastapi(app)
        with TestClient(app) as client:
            started = time.monotonic()
            response = client.post(
                f"/observability-check/{secret}?private={secret}",
                json={"private": secret},
                headers={"Authorization": f"Bearer {secret}",
                         "traceparent": f"00-{trace_id}-1234567890123456-01"},
            )
            elapsed = time.monotonic() - started
            if response.status_code != 200 or elapsed >= args.max_request_seconds:
                raise AssertionError(f"request failed or blocked: status={response.status_code}, seconds={elapsed}")
    flush_telemetry()
    print(json.dumps({"trace_id": trace_id, "request_seconds": round(elapsed, 4)}))
    if not args.emit_only:
        verify(trace_id, secret, args.elasticsearch, args.jaeger, args.prometheus)


if __name__ == "__main__":
    main()
