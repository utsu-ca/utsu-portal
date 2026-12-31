# Observability quick start

The supported local stack is the base Compose file plus the dev override. It routes
application telemetry through the OpenTelemetry Collector:

- Logs to Elasticsearch.
- Traces to Jaeger.
- Metrics to Prometheus.
- Grafana provides the **Portal operations** dashboard and log-to-trace links.

Follow [Docker development](docs/development/docker.md#start) to create the local
environment file and start the stack. For backend-only startup, service addresses,
retention, and the synthetic ingestion check, see
[Local observability](docs/development/docker.md#local-observability).

## Application instrumentation

The dev override enables telemetry automatically. Other environments explicitly
install the `observability` extra and set `PORTAL_TELEMETRY_ENABLED=1` plus an
`OTEL_EXPORTER_OTLP_ENDPOINT` pointing to an OTLP/HTTP Collector.

Shared application bootstrap already initializes telemetry. Use the existing
approved operation helpers at shared boundaries rather than registering global
OpenTelemetry providers or adding framework auto-instrumentation. See
[Application telemetry](docs/development/docker.md#application-telemetry) for
settings, instrumentation coverage, privacy rules, and delivery limitations.

## Related systems

- [Deployment](../../docs/production/Deployment.md) documents the supported deployment contract,
  including encrypted direct-to-bucket storage.
- [Audit architecture](docs/design/06-architecture-implementation.md) describes
  architecture work; operational telemetry does not replace application audit records.

The old standalone monitoring stack and its integration examples are retired.
The local stack is for synthetic development data only. Production requires separate
TLS/authentication, private networking, durable capacity, retention, and access controls.
