# Docker development

Docker Compose 2.32 or newer is the supported local development environment. The standalone SQLite launcher
is retired. The [base Compose file](../../deploy/docker-compose.yml) runs the deployment-style services, and the
[dev override](../../dev_tools/docker-compose-dev.yml) adds hot reload, local sign-in accounts, and observability.

## VS Code Dev Container

Install Docker and the VS Code Dev Containers extension, open this repository in VS Code, and choose
**Dev Containers: Reopen in Container**. The first creation installs Python 3.12, Node.js 22, backend
development and service extras, and the locked frontend dependencies. The Python virtual environment is
inside the container; a dedicated Docker volume isolates `web/node_modules` from the host. Rebuild the
container after changing Python or frontend dependency manifests.

From the container terminal, run `python -m pytest` for backend tests or `npm --prefix web test` for
frontend tests. `npm --prefix web run build` writes the ignored full frontend bundle to `web/.dist/` for source-development serving.

The editor container does not start the application stack or mount the Docker socket. Run the commands
below in a **host terminal** to start and manage the existing stack, and open its URLs in the host browser.
Its loopback-only ports are not reachable at `127.0.0.1` from the editor container; run the seeder and
live integration checks in a host terminal as well. The editor container and stack share source files,
but the stack has its own dependencies and lifecycle.

## Start

From the repository root, create a local environment file once and reuse it on subsequent starts:

```sh
mkdir -p secrets
(umask 077; set -C; printf 'PORTAL_SECRET=%s\nPORTAL_DB_PASSWORD=%s\n' \
  "$(openssl rand -hex 32)" "$(openssl rand -hex 24)" > secrets/dev.env)
```

Changing the portal secret can make existing encrypted records unreadable. The database password should be
URL-safe. Neither value should be reused from production.

```sh
docker compose --env-file secrets/dev.env -p utsu-portal-dev \
  -f deploy/docker-compose.yml -f dev_tools/docker-compose-dev.yml up --build --watch
```

Open http://127.0.0.1:5173/static/ and sign in as `admin@dev-local.test` or another `<role>@dev-local.test` account.
The dev override disables Turnstile and routes email to the [local inbox](http://127.0.0.1:8025/) instead of
sending it externally. Request a one-time sign-in code in the portal, then open the inbox to read it.
HSTS is disabled only for this loopback HTTP development stack. Keep HSTS enabled for production HTTPS deployments.
Encrypted uploads persist in the local bucket volume; its encryption key is stored in a separate named volume.
Keep both volumes together with the database.
It also enables the experimental student aid review queue for testing; it is not a complete committee process.
`applicant+1@dev-local.test` through `applicant+3@dev-local.test` have no staff roles.
Restarting the portal keeps existing dev accounts and their IDs; no database reset is needed.

## Branding and visual testing

The dev stack uses normal one-time-code sign-in with a local mail sink and synthetic accounts. Its persisted
development marker appends `-dev` to the configured name, tints the configured user and admin colours red,
and identifies the environment in the footer. This remains true if dev-account seeding is later disabled.
It is a production-like appearance, not a production security configuration. Use synthetic data only.

An example theme is in [dev_tools/branding/theme.json](../../dev_tools/branding/theme.json). To use it with the
direct Compose workflow, add the visual override to the same command:

```sh
docker compose --env-file secrets/dev.env -p utsu-portal-dev \
  -f deploy/docker-compose.yml -f dev_tools/docker-compose-dev.yml -f dev_tools/docker-compose-visual.yml up --build --watch
```

Edit that JSON to change the display name, hex colours and copyright. Optional `logo` and `favicon` entries
are bare file names in the same directory; place the corresponding files there. Changes appear on reload
without rebuilding. For a different directory, change the read-only mount in the
[visual override](../../dev_tools/docker-compose-visual.yml). With `tools/deploy.sh --dev`, branding is instead
selected by `branding` in [config/portal.yaml](../../config/portal.yaml); its default is
[config/branding/theme.json](../../config/branding/theme.json).

### Step-by-step browser test

The [public visitor test](../../web/e2e/public-journey.spec.js) opens Chromium, follows these steps, and attaches
a full-page screenshot to each successful checkpoint:

1. Open `/static/index.html` and verify the home page, development name and footer (`01-home.png`).
2. Click **Sign in or create an account** and verify email-code sign-in (`02-sign-in.png`).
3. Click **Create an account** and verify the registration form (`03-registration.png`).

It uses the real portal APIs and makes no account changes or mail requests. The preflight requires a healthy
loopback dev portal; a missing backend or failed API response fails the test rather than generating a success
report. Start the stack above first, then run in a **host terminal** with Node.js installed:

```sh
cd web
npm ci
npx playwright install chromium
npm run test:e2e
npm run test:e2e:report
```

On Linux, if Playwright reports missing browser system libraries, install them with
`npx playwright install-deps chromium` using your normal administrator workflow. A headed browser also needs
a graphical display; headless runs do not. `npm run test:e2e:guided` opens the browser and Playwright Inspector:
use **Step over** to walk through actions, or **Resume** to continue. This is interactive and not a CI command.
The HTML report shows named steps and screenshot attachments; `web/test-results/` holds PNGs and failure traces.
Both output directories are ignored by Git and replaced on later runs. Copy reports you need to retain.

Use `PORTAL_E2E_URL=http://127.0.0.1:8000 npm run test:e2e` to target the backend's built frontend, or change the
port to match your stack. The URL must be a loopback origin, without a path. From the editor container, host
loopback services are not reachable; run this against the stack from the host, or start a separate local portal
inside the container. The runner deliberately does not start, stop or reset an existing stack.

To extend the journey, add a `test.step` with a documented action, an assertion on its outcome and a `checkpoint`
call. Add authenticated flows separately using synthetic accounts and the local mail sink; avoid capturing OTPs,
tokens or real personal data. The current test captures screenshots for human/vision review, not automatic visual
regression comparisons. For those, add reviewed `toHaveScreenshot` baselines and pin the browser, fonts and
rendering environment. The runner fixes viewport, locale and timezone, waits for fonts and disables screenshot
animations. Control dynamic dates/data as well, and add member/admin and mobile journeys as needed. The dev tint
means screenshots intentionally differ from production. Vitest remains the separate jsdom unit-test runner.

### Optional AI/vision sanity check (Midscene)

[Midscene Test](https://www.midscenejs.com/midscene-test/overview) accepts natural-language YAML steps and uses a
vision model to act on the browser and check the rendered UI. The optional
[public sanity case](../../dev_tools/visual/cases/public-sanity.yaml) follows the same home, sign-in and registration
journey as Playwright, but uses `act`, `waitFor` and `assert` instead of hand-written click locators.
It only opens the registration form: it does **not** sign up a user, send mail or complete OTP verification.

This is an experimental, manually opted-in sanity check, not a required CI gate or a replacement for the
deterministic Playwright and Vitest suites. AI assertions are probabilistic, incur model latency/cost, and are not
pixel-baseline comparisons. Midscene's legacy `tasks/flow` runner is in maintenance mode; this implementation uses
the current `cases/steps` framework. Skyvern is an alternative for longer AI browser workflows; Maestro offers
declarative YAML flows but its Chromium web support is beta. Midscene fits the existing Playwright/browser tooling.

#### Optional dependencies and model approval

The separate [package manifest](../../dev_tools/visual/package.json) pins `@midscene/test`, `@midscene/web` and
`playwright`. They are **not** installed by `npm ci` in `web/`, backend extras, the dev container or the portal
image. Install them only when you want this check, using a terminal that can reach the local test stack:

```sh
cd dev_tools/visual
npm ci --ignore-scripts
npx playwright install chromium
npm run check
npm run nodes
```

`check` validates the guards and YAML against the installed framework without a model call; `nodes` generates an
ignored Node Spec for YAML authors. Chromium needs the same Linux system libraries as the Playwright runner.
Prefer the Docker runner below if you do not want these dependencies or browser libraries on the host.
The optional dependency tree currently has npm audit advisories in transitive dependencies (including Zod and
Puppeteer's browser-download/proxy stack). Review `npm audit` before use; keep this tooling isolated from
production and do not use `npm audit fix --force` to downgrade away from the supported Test APIs.

Configure an **approved** vision-model endpoint using Midscene's
[model configuration](https://www.midscenejs.com/model-config). Supply `MIDSCENE_MODEL_BASE_URL`,
`MIDSCENE_MODEL_NAME`, `MIDSCENE_MODEL_FAMILY`, and any required `MIDSCENE_MODEL_API_KEY` through the shell or a
secret manager. This handwritten config does not load `.env`. Never commit model credentials.
Screenshots, prompts and page content go to the configured model: use synthetic data only, and a locally hosted
model when policy prohibits sending it externally. Installing packages does not authorize model use.

After endpoint/data approval, optionally run `npx midscene-test model verify` (this contacts the model), then:

```sh
PORTAL_VISUAL_MODEL_ENABLED=1 \
PORTAL_E2E_URL=http://127.0.0.1:5173 \
  npm test
```

`PORTAL_VISUAL_MODEL_ENABLED=1` is required before browser/model setup. The target must be a loopback origin and
serve healthy APIs, the built/Vite frontend and branding; `/api/version` must report the persisted dev marker.
The browser blocks external-origin requests and non-GET/HEAD requests, so even an unexpected AI action cannot
submit this form or send mail. Blocked requests and browser errors fail the run. The runner does not start, stop,
seed or reset a stack. A loopback URL is not proof that its database is synthetic; verify the data yourself.

#### Dedicated Docker runner (preferred isolation)

The [runner Dockerfile](../../dev_tools/visual/Dockerfile) installs the optional packages and matching Chromium
inside its own image, and runs the model-free checks during the build. Its allowlisted build context excludes
host `node_modules`, model credentials, reports and other repository files. It does not change the portal image,
the standard frontend dependencies or the normal dev stack.

Start the synthetic dev stack as described above. In a **host terminal**, from the repository root, define a
helper using the same project and environment file as your running stack:

```sh
visual_compose() {
  docker compose --env-file secrets/dev.env -p utsu-portal-dev \
    -f deploy/docker-compose.yml -f dev_tools/docker-compose-dev.yml \
    -f dev_tools/docker-compose-visual-runner.yml "$@"
}

visual_compose build visual-runner
visual_compose run --rm --no-deps visual-runner npm run check
```

The [Compose override](../../dev_tools/docker-compose-visual-runner.yml) adds an opt-in `visual-runner` service.
It shares **only the network namespace** of the already-running `web` container, so the browser reaches Vite at
`http://127.0.0.1:5173` without relaxing the loopback-only guard or using host networking. Vite proxies the real
portal APIs. The host's `PORTAL_WEB_PORT` can differ; the internal Vite port remains 5173. Use the same Compose
project as `web` (for a generated stack, change the helper's `-p`). `--no-deps` avoids starting or restarting the
application stack. This runner requires the dev Vite service, not a production deployment.

After approving the model endpoint and confirming synthetic data, export the model settings described above and:

```sh
PORTAL_VISUAL_MODEL_ENABLED=1 visual_compose run --rm --no-deps visual-runner
```

Only the listed model settings and opt-in flag are passed to the runner; portal/database secrets are not passed
or mounted. Model settings are supplied at runtime, not baked into image layers. If using a local model, its
endpoint must be reachable from the `web` network namespace: host loopback is not container loopback. Do not
publish Compose configuration or container inspection output containing model API keys.

The image runs as the non-root `node` user. Compose drops Linux capabilities, prevents privilege escalation,
makes the root filesystem read-only, uses a private temporary filesystem and shared-memory allocation, and limits
memory, CPU and process count. It mounts only a dedicated named results volume: no host source directories,
credentials, browser profiles or Docker socket. The browser's read-only request policy remains in force.
The shared network can still reach other dev services and the approved model endpoint; this is **not** an egress
firewall. A container reduces host exposure but does not repair the dependency advisories or provide VM-level
isolation. Use a disposable VM as well if stronger isolation is required.

Reports persist in the project's `visual-run-results` volume after `--rm`. Export them without mounting a host
directory into the runner:

```sh
visual_compose run --rm --no-deps -T --entrypoint tar visual-runner \
  -C /runner/midscene_run -cf - . > dev_tools/visual/midscene-results.tar
```

The archive contains the HTML reports, result summaries and checkpoint PNGs. It is ignored by Git. Preserve each
archive before rerunning if you need its screenshots; checkpoint filenames are reused. Normal container removal
does not delete the volume. `down -v` on this Compose project permanently deletes it and the other project data.
The runner is a one-shot test process, not a daemon or public web service.

#### Results and extending the flow

The framework prints the HTML report and result paths under `dev_tools/visual/midscene_run/`; the report includes a
step/screenshot timeline, and results include machine-readable summaries. Deterministic `portal.checkpoint` nodes
also save `01-home.png`, `02-sign-in.png`, and `03-registration.png` under `midscene_run/screenshots/`.
These directories are ignored by Git. Checkpoint names overwrite on subsequent runs; archive a run before
repeating it. Steps have a 60-second default timeout, AI actions have an eight-cycle planning limit, and the first
failure stops further case scheduling. Browser and Agent cleanup is registered with the framework.

Extend the YAML with focused user intents and explicit outcome assertions. For an actual signup flow, create a
separate write-enabled test with unique synthetic users, deterministic mail-sink OTP retrieval, an API assertion
on account state and explicit cleanup. Do not weaken this read-only sanity check or put OTPs, tokens or real
personal data in screenshots/reports. No model-backed result is claimed until it has been run with an approved
provider; local configuration/YAML checks alone do not verify visual reasoning.

## What starts automatically

| Service | Purpose | Default host address |
|---|---|---|
| `web` | Vite serves Svelte with hot reload and proxies API, SSO, and branding requests on the same origin. | `127.0.0.1:5173/static/` (`PORTAL_WEB_PORT`) |
| `portal` | FastAPI/Uvicorn, ready checks, and OpenTelemetry for HTTP traces and metrics. | `127.0.0.1:8000` (`PORTAL_PORT`) |
| `postgres` | Application and audit records in the project's named volume. | Internal only |
| `redis` | Shared events and rate limits across portal processes. | Internal only |
| `mail-sink` | Captures sign-in codes and other mail without relaying. SMTP is internal only; messages are kept in memory. | `127.0.0.1:8025` (`PORTAL_MAIL_INBOX_PORT`) |
| `bucket` | RustFS S3-compatible service for synthetic development files; data persists in `dev-bucket-data`. | `127.0.0.1:19001` (`PORTAL_BUCKET_DEV_PORT`) |
| `bucket-key-init` | Creates the persistent development RSA key if absent. | Internal only |
| `bucket-init` | Creates the development bucket and enables versioning and browser CORS. | Internal only |
| `bucket-worker` | Verifies queued encrypted uploads. | Internal only |
| `bucket-cleanup` | Cleans up abandoned bucket uploads. | Internal only |
| `jaeger` | Receives OpenTelemetry traces; search for `utsu-portal` after making a portal API request. Trace storage is in memory. | `127.0.0.1:16686` (`PORTAL_JAEGER_PORT`) |
| `prometheus` | Receives OpenTelemetry HTTP metrics and retains them for seven days in a named volume. | `127.0.0.1:9090` (`PORTAL_PROMETHEUS_PORT`) |
| `elasticsearch` | Single-node log search backend with persistent named-volume storage and a 1 GiB memory limit (512 MiB JVM heap). | `127.0.0.1:9200` (`PORTAL_ELASTICSEARCH_PORT`) |
| `elasticsearch-init` | One-shot initialization of log mappings, data stream, and retention policy; successful exit is expected. | Internal only |
| `otel-collector` | Receives application OTLP logs, traces and metrics, batches them and forwards to Elasticsearch, Jaeger and Prometheus respectively. | `127.0.0.1:4318` (`PORTAL_OTLP_PORT`, OTLP/HTTP) |
| `grafana` | Provisioned Prometheus, Jaeger, and Elasticsearch data sources, log-to-trace links, and the **Portal operations** dashboard. First-use credentials are `admin` / `admin`. | `127.0.0.1:3000` (`PORTAL_GRAFANA_PORT`) |

Compose Watch syncs frontend edits into Vite without rebuilding a static bundle. Backend source
changes restart the API container, and dependency-manifest changes rebuild the corresponding image.
Application logs are sanitized JSON on stderr and exported once through OTLP to Elasticsearch. Container and
collector diagnostics remain available through **Compose logs**; Kibana, Logstash, Alertmanager, and the
experimental separate audit database are not started.

```sh
docker compose --env-file secrets/dev.env -p utsu-portal-dev \
  -f deploy/docker-compose.yml -f dev_tools/docker-compose-dev.yml logs -f portal
```

## Local S3-compatible bucket

The dev stack starts RustFS with the synthetic credentials `portal-test` / `portal-test-only`.
It is for local synthetic data only: never expose it publicly or use it for production or sensitive data.
The dev override enables uploads and provisions a versioned `portal-dev` bucket, exact-origin CORS,
a persistent RSA key, a verifier and a cleanup worker. Browser PUT URLs use the loopback endpoint;
trusted API and worker reads use the internal Compose address. The bucket, key and database volumes
persist across ordinary restarts and `down`; `down -v` deletes them. Never remove one independently:
losing the key or bucket makes stored files unreadable.
Upload keys rotate on demand after 90 days by default (`PORTAL_BUCKET_ROTATION_DAYS`); the persistent
root key and encrypted key history must be retained for old files.

Production remains disabled by default and requires separate secure configuration; see
[encrypted direct-to-bucket files](../production/Deployment.md#encrypted-direct-to-bucket-files).

Start just the bucket and run the live S3 contract and upload-flow checks against temporary test buckets:

```sh
docker compose --env-file secrets/dev.env -p utsu-portal-dev \
  -f deploy/docker-compose.yml -f dev_tools/docker-compose-dev.yml up -d bucket
TEST_RECEIPT_BUCKET_ENDPOINT=http://127.0.0.1:19001 \
  .venv/bin/python -m pytest dev_tools/integration/test_bucket_transport_live.py
```

Change the endpoint port if `PORTAL_BUCKET_DEV_PORT` is overridden. These tests use temporary buckets;
a separate disposable `bucket-test` service is also available via `--profile bucket-test` in
[dev_tools/docker-compose-dev.yml](../../dev_tools/docker-compose-dev.yml).

### Upload lifecycle and troubleshooting

The browser encrypts the file, obtains upload authorization, PUTs its ciphertext to the bucket, and requests
completion. The bucket worker verifies the object and makes its reference available to the
submitting form. Unattached uploads eventually expire and are removed by the cleanup worker; completed
receipts are retained. The development browser waits up to one minute for verification.

If completion remains in `verifying`, check `bucket-worker`, `bucket`, and `bucket-init` with Compose logs.
The worker retries temporary bucket errors on its next run (every two seconds in the dev stack), until the
upload grant expires. Check that the bucket and key volumes and database belong to the same project, and
that the browser-facing and internal bucket endpoints are reachable from their respective containers.
A missing object or failed integrity check is terminal: submit a new upload after correcting the cause.
Do not delete the persistent volumes to troubleshoot an existing upload.

## Local observability

The base Compose file plus the dev override is the single supported local observability stack.
All published dev ports bind to loopback.
Elasticsearch authentication is disabled for local synthetic data only. Do not expose this stack publicly or
send production, personal, or financial data to it.

To start only the observability services, using the same project and environment file as above:

```sh
docker compose --env-file secrets/dev.env -p utsu-portal-dev \
  -f deploy/docker-compose.yml -f dev_tools/docker-compose-dev.yml up -d otel-collector grafana
```

Check Elasticsearch readiness with `curl --fail http://127.0.0.1:9200/_cluster/health`.
In Grafana Explore, select Jaeger after making a portal API request, or Prometheus to query HTTP metrics.
The Elasticsearch data source queries the `logs-portal-*` data stream with an `@timestamp` date field,
`message`, and `log.level`. Expand a log in Explore and follow its `trace.id` link to Jaeger.
Elasticsearch and Grafana data persist across container restarts; Jaeger traces do not.
The log lifecycle policy rolls over at one day or 256 MiB per primary shard and deletes rolled-over indices
after seven days. This is asynchronous retention, not a hard disk quota: monitor disk usage.
The **Portal operations** dashboard shows HTTP traffic/errors/p95 latency, operation failures, worker
last-success age, and Collector queue/export failures. Rate panels need multiple scrapes to populate;
worker panels are empty until the corresponding maintenance command runs.

### Application telemetry

The shared bootstrap initializes telemetry once per process, using private providers so framework-native
tracing cannot silently capture raw URLs. Do not wrap it in `opentelemetry-instrument`, register global
providers, or add a second FastAPI instrumentor. Importing core or starting it normally does not require the OTel SDK.
The dev image includes the SDK; other images can opt in with `PORTAL_EXTRA_DEPS=,observability`.
For a host Python environment, install `python -m pip install -e '.[observability]'`.

| Setting | Purpose |
|---|---|
| `PORTAL_TELEMETRY_ENABLED=1` | Explicit opt-in; automatically enabled by the dev override. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Collector base URL, e.g. `http://127.0.0.1:4318` for a host process. |
| `OTEL_SERVICE_NAME` | Override the default portal/auth/mail/worker service identity; use distinct names for separate services. |
| `PORTAL_ENVIRONMENT` / `PORTAL_COMMIT` | Environment (default `local`) and version (default `development`). Each process also gets a random instance ID. |
| `PORTAL_LOG_LEVEL` | Python logging threshold, default `INFO`. |
| `OTEL_TRACES_SAMPLER` / `OTEL_TRACES_SAMPLER_ARG` | Standard SDK trace sampling; dev uses `parentbased_traceidratio` and `1.0`. |
| `OTEL_METRIC_EXPORT_INTERVAL` | Metric export interval in milliseconds, default `5000`. |

Instrumentation covers HTTP requests (excluding health/readiness probes), the shared encrypted store boundary,
receipt verification/reads, SMTP delivery, split-auth HTTP calls, and maintenance runs.
Requests use route templates, not raw URLs. W3C `traceparent` propagates across split-auth requests;
incoming baggage and tracestate are deliberately not forwarded. Browser tracing and third-party library
auto-instrumentation are not enabled.

Logs include service identity, severity, code location, approved operation/outcome, and active trace/span IDs.
Existing free-text messages, arbitrary extras and exception text/tracebacks are omitted rather than attempting
to redact unknown sensitive data. Exception types remain available. This also suppresses console sign-in codes
when telemetry is enabled: use the dev mail inbox. Never capture SQL parameters, bodies, auth headers, file
paths, signed URLs, or financial data in new spans/logs. Audit records remain in the application store and are
not replaced by sampled traces or operational logs.

SDK trace/log queues are bounded at 2,048 records each; exporters run off the request path with two-second
request timeouts. The Collector has a 256 MiB container limit, a memory limiter, batching, bounded exporter
queues and retries. Its own failures are visible in Compose logs and Prometheus metrics; SDK export failures
remain on stderr without recursively exporting them. Buffers are in memory, not durable delivery: outages or
queue overflow can lose telemetry. Maintenance commands flush before exit; SDK providers shut down on normal
process exit. Hard kills can lose pending data.

### Verify ingestion

With the local stack running and `.[observability,dev]` installed in a Python environment:

```sh
PYTHONPATH=src OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 \
  python dev_tools/integration/check_observability.py
```

The check uses temporary files, an in-memory store, and a synthetic mail operation; it does not sign in, send
mail, or touch portal databases. It verifies one correlated request log/server span, storage/database events,
a request metric for that exact process instance, and absence of a private sentinel from all returned telemetry.
It prints the trace ID and request duration. Use `--elasticsearch`, `--jaeger`, and `--prometheus` for alternate
host ports; `--emit-only` checks request responsiveness without querying backends, and
`--max-request-seconds` changes the default one-second bound for slower machines.

To test outages, stop backends only in a dedicated test Compose project, run the check with `--emit-only`,
then restart the backends and repeat the full check. Do not stop services belonging to another developer.
Re-run `up -d otel-collector grafana` after editing configuration files; restart Grafana if an existing bind-mounted
provisioning file changed. For production, separately configure TLS/authentication, private networking, durable
capacity and retention, and access controls before using these local-only configurations.

## Load sample records

`dev_tools/seed.sh` fills a running dev portal with sample applicants, form submissions and bursary applications. It is
an external client: it makes the same HTTP calls a browser does, signs in as `admin@dev-local.test`, and reads
sign-in codes from the dev mail inbox. It never touches the database, so it works on whatever instance is running and
runs the real validation. Nothing is seeded at start-up.

```sh
tools/deploy.sh --dev                # start the stack first
dev_tools/seed.sh                    # roster + 30 submissions each for AGM, Senate and SABP
dev_tools/seed.sh --only senate sabp --per-program 10
dev_tools/seed.sh --skip-roster      # run it again: nothing is duplicated
```

It generates a fake roster and form exports (`dev_tools/generators/generate_fake_*.py`), imports the roster, then for each
program that is enabled on the instance registers and verifies a student account (`student+NNNN@dev-local.test`,
where `NNNN` is the roster's four-digit identifier) for applicants the portal verifies, and files their application.
Half of the SABP applicants also get synthetic banking details. Programs that are not enabled are skipped, so it works
on a subset deployment. The data is deterministic, so a second run uses the same people.

- **Roster.** It refuses to replace a roster that is already loaded. Use `--skip-roster` when an earlier seed loaded it,
  or `--replace-roster` to overwrite it.
- **Speed.** Auth endpoints allow 30 requests a minute per client and the seeder waits when told to, which makes a
  full seed slow. Redeploy with `PORTAL_RATE_LIMIT_AUTH=0 tools/deploy.sh --dev` and it takes about a minute.
- **Safety.** It needs `PORTAL_DEV_ADMIN=1` on a localhost `PORTAL_BASE_URL`, and refuses a non-local `--url`
  unless `--allow-remote` is given for a test environment you own.
- **Other instances.** Point it elsewhere with `--url` and `--mail-url` (or `PORTAL_URL` and `PORTAL_MAIL_URL`);
  `dev_tools/seed.sh` reads `PORTAL_PORT` and `PORTAL_MAIL_INBOX_PORT` when you run the stack on other ports.

To reset the dev project, `docker compose ... down -v` removes all its named volumes, including the database,
bucket, encryption key and monitoring data. This permanently deletes the project's local data.

## Stop and deploy

To stop containers without deleting the database and monitoring volumes:

```sh
docker compose --env-file secrets/dev.env -p utsu-portal-dev \
  -f deploy/docker-compose.yml -f dev_tools/docker-compose-dev.yml down
```

For the generated stack, use `-p utsu-portal-generated`. `down -v` deletes that project's data; do not use it
unless you want to reset the project.

Deploy the standard [portal image](../../Dockerfile), not the dev override, to Cloud Run or Azure Container Apps.
The image build runs the frontend build automatically and `tools/build.sh` selects its exact composition from
`config/portal.yaml`. Set the public `PORTAL_BASE_URL`, inject secrets, and use managed persistence via `PORTAL_STORE`
and `DATABASE_URL` (and `PORTAL_REDIS_URL` if using Redis). Keep dev sign-in accounts disabled in deployments.
Neither managed platform nor this Compose workflow requires a local Knative installation.
[Knative Serving](https://knative.dev/docs/install/) is optional for testing revisions or scale-to-zero on Kubernetes.
