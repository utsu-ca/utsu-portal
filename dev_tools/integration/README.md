# Live integration checks

These checks are opt-in and use synthetic data. Run commands from the repository root. The default `python -m pytest` still runs `tests/`, including the historical batch integration tests and the local HTTP/SMTP harness. It does not start or require a Compose stack.

## Object storage

Install the `dev` and `buckets` extras in the test environment. Use the `bucket-test` profile in [`dev_tools/docker-compose-dev.yml`](../docker-compose-dev.yml), or the local dev bucket if already running. Never point these checks at a deployed or shared bucket service.

```sh
# Choose an unused project name and make sure local port 19000 is free.
docker compose -p utsu-bucket-integration -f dev_tools/docker-compose-dev.yml --profile bucket-test up -d bucket-test
curl --fail --retry 15 --retry-connrefused --retry-delay 1 http://127.0.0.1:19000/health
TEST_RECEIPT_BUCKET_ENDPOINT=http://127.0.0.1:19000 python -m pytest -q dev_tools/integration
docker compose -p utsu-bucket-integration -f dev_tools/docker-compose-dev.yml --profile bucket-test down
```

Without `TEST_RECEIPT_BUCKET_ENDPOINT`, both tests skip. They use temporary buckets and synthetic credentials. Coverage includes CORS preflight, signed length and checksum enforcement, overwrite rejection, versioned reads, and an encrypted upload through API authorization, worker verification, and staff review. The API runs in process with SQLite; this is not a browser or full-Compose test.

## Observability

Follow the [local observability guide](../../docs/development/docker.md#verify-ingestion) to run `check_observability.py` against the local Collector, Elasticsearch, Jaeger, and Prometheus. It sends synthetic telemetry without using portal accounts or databases.
