# Copilot instructions

UTSU portal: a FastAPI backend (`core`, distribution `utsu-core`) with program plug-ins (AGM, Senate, SABP bursary, clubs, chat/discussion, voting) and a Svelte 5 frontend in `web/`. Migration is in progress; see README.md for what is and isn't implemented.

## Commands

Backend (Python ≥ 3.12; `pyproject.toml` sets `testpaths = ["tests"]` and `pythonpath = ["src"]`). For tests that start the source portal with its UI, first run `npm ci && npm run build` in `web/`:

```sh
pip install -e '.[dev]'                      # add extras as needed (observability, sql, buckets, payments...)
python -m pytest                             # full suite
python -m pytest tests/agm/test_x.py::test_name -q   # single test
UTSU_FAKE_USER_COUNT=210 python -m pytest tests/devtools/test_generated_user_load.py -q
```

Live integration checks (object storage, observability) are opt-in: see `dev_tools/integration/README.md`. Some tests need Node.js.

Frontend (run inside `web/`):

```sh
npm test                                     # vitest run
npx vitest run path/to/file.test.js          # single test file
npm run build                                # full build -> web/.dist/ (ignored)
npm run build:core                           # core-only -> web/.core-dist/ (ignored)
PORTAL_FRONTEND_PROGRAMS=clubs npm run build:subset   # -> web/.subset-dist/ (ignored)
```

Local stack: follow `docs/development/docker.md` (Docker Compose with `deploy/docker-compose.yml` and `dev_tools/docker-compose-dev.yml` gives hot reload, Postgres, Redis, observability, mail sink). `python dev_tools/mail_sink.py` catches mail locally (SMTP 127.0.0.1:1025, inbox at :8025). `PORTAL_DEV_ADMIN=1` seeds `<role>@dev-local.test` accounts (localhost `PORTAL_BASE_URL` only).

## Architecture

- `src/core/app.py` assembles the app; `bootstrap.py` builds shared infrastructure without importing program routers. Each module's optional `configure(ctx)` runs for **all** modules before any `router(ctx)` is assembled — register shared services/submission policies in `configure`.
- Programs live in sibling packages `src/{agm,senate,sabp,clubs,chat,voting}/` and are imported directly (`agm`, `sabp`, ...), not through `core.programs.*` (removed; see the migration table in README.md for other moved paths, e.g. `core.plugins.host`, `core.access.*`, `core.audit.*`, `core.security.protection`, `core.mail.live`).
- Plug-ins are discovered via manifests (`src/core/plugin_manifests/*.json`, entry point group `utsu.portal.plugins`) and loaded lazily by `src/core/plugins/host.py`/`runtime.py`. `PORTAL_ENABLED_PLUGINS` lists program plug-in ids only; core modules (auth, forms, notices, messaging, …) are always on. `chat` (discussion) and `voting` are opt-in. Manifests declare owned collections/forms; plug-ins must not claim core collections.
- Forms are declared by each plug-in's manifest (`src/{agm,senate,sabp}/forms/`). Plug-ins access submissions via `ctx.forms.for_owner(owner)` (owner-scoped `FormsView`), never the raw shared store; core routes use `core_view()`.
- Storage is `src/core/dbstore/` (memory, sqlite, SQL, Firestore backends + encrypted wrapper). `replace` is an atomic per-document compare-and-swap; generic `create` is a non-atomic get-then-put; there are no cross-document transactions. Sensitive collections/fields are declared in `src/core/security/protection.py`.
- Auth can run split (separate auth service, `src/core/authsvc/`); the portal fails closed if it is unreachable. Roster, banking and program decisions are not cross-service transactions.
- The standard wheel is core-only; program packages ship as separate distributions built by `tools/build_split_distributions.py`.
- Telemetry uses private OTel providers. Do not register global providers, wrap the app in `opentelemetry-instrument`, or add FastAPI auto-instrumentation (raw URLs get exported, spans duplicate).
- Secrets can be supplied through a `_FILE` variant of the env var.

## Frontend conventions

- Program frontends live in each program's `frontend/` dir (e.g. `src/agm/frontend/`) with a `portal-frontend.json` manifest (`directory: "."`); built-in contributions are registered in `web/program-composition.js`. Contribution id `sap` is the SABP program, `discussion` is `chat`.
- Program code imports host services/components from `@utsu/portal` (exports maintained in `web/src/lib/portal-api.js`), never via relative paths into `web/src`.
- `PORTAL_FRONTEND_PROGRAMS` subsets must include dependencies explicitly (`voting` requires `discussion`). Non-full builds must not target the full static output. Backend authorization is always enforced independently of what the frontend includes.
- Core-only/subset bundles are served by pointing `PORTAL_STATIC_DIR` at them; the bundle must match enabled backend programs.
- Run `npm run build` to refresh the ignored `web/.dist/` for source-development serving. Wheels build their own core-only fallback.

## Workflow & hygiene

- Isolate concurrent editing sessions in separate Git worktrees; reserve shared checkouts for read-only audits so parallel sessions do not collide on moves, `web/src/app.css`, or frontend bundle rebuilds.
- Update `.github/copilot-instructions.md` (and check referenced paths on disk) whenever directories or entry points are renamed or moved. Prefer updating committed docs or instructions over relying on ad-hoc memory notes for active migrations.
- Exclude generated artifacts (`web/.dist/`, `web/.core-dist/`, `web/.subset-dist/`, `htmlcov/`, `coverage.xml`) from code and documentation audits unless specifically inspecting compiled assets or coverage output.
- Use `/security-review` for vulnerability audits, and the reusable definitions in `.github/skills/repo-audit/SKILL.md` and `.github/agents/audit.agent.md` for recurring code, dead-code, and documentation audits.
- Leave subagent model selection on harness defaults unless a specific, verified model ID is explicitly requested.
- Prefer Pylance LSP/reference/import tools (and scoped `grep` with file globs) over `bash` `grep`/`find`/`python -c` for code navigation, dead-code checks, and import audits.