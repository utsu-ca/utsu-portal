# Developer Tooling & Local Environment

All local development Compose stacks, observability docs, and testing/seeding utilities live under `dev-tools/`.
Production deployment files live under [`deploy/`](../deploy/README.md).

## Layout

```text
dev-tools/
  README.md                        This index
  docker-compose-dev.yml           Dev overlay (live mounts, Vite, mail-sink, bucket + optional profiles)
  docker-compose-visual.yml        Visual test branding overlay
  docker-compose-visual-runner.yml Playwright/Midscene visual sanity runner (profiles: [visual])
  OBSERVABILITY-QUICKSTART.md      Local Jaeger / Prometheus / Elasticsearch / Grafana notes
  dev_app.py                       Dev FastAPI entrypoint
  dev_bucket_setup.py              Dev bucket key/CORS initializer
  mail_sink.py                     Local SMTP + HTTP inbox sink
  seed.sh                          Wrapper to run seed_portal.py against the local dev stack
  seed_portal.py                   Sample data seeder
  integration/                     Live object-storage & observability integration checks
  visual/                          Playwright/Midscene visual sanity Dockerfile & cases
  branding/                        Visual test branding fixture
```

## Quick commands

Run from the repository root:

```sh
# Build a leaner dev image (core-only static assets; Vite serves the live UI)
tools/build.sh --dev --tag utsu-portal:dev

# Start dev stack (lean: no observability stack by default)
tools/deploy.sh --dev --image utsu-portal:dev

# Start dev stack with full observability (Jaeger, Prometheus, Elasticsearch, OTel Collector, Grafana)
tools/deploy.sh --dev --observability --image utsu-portal:dev

# Seed sample data into the running dev stack
dev-tools/seed.sh

# Stop the stack (also tears down optional profiles)
tools/deploy.sh --dev --down
```

## Optional dev Compose profiles

In `dev-tools/docker-compose-dev.yml`:

- `observability` — Jaeger (`:16686`), Prometheus (`:9090`), Elasticsearch (`:9200`), OTel Collector (`:4318`), and Grafana (`:3000`).
- `bucket-test` — disposable tmpfs RustFS bucket (`127.0.0.1:19000`) for `dev-tools/integration`.
