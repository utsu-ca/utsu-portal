# UTSU core

`core` is the backend and web client for UTSU applications, including AGM registration, Senate applications and
the Student Aid Bursary Program (SABP). The former `utsu_portal`, `utsu_programs`, `utsu_std` and `utsu_mail`
packages have moved under `core` (itself renamed from `utsu_core`; the distribution is still `utsu-core`).
Update external imports accordingly.

**Migration is in progress.** The historical CSV/SQLite batch processors have been removed; the live portal does
not replace every former workflow. The entire SABP program is experimental; bulk historical application migration
and payment reconciliation/EFT export are not implemented. Do not rely on the current system for a production aid cycle.
The [production docs](docs/production/Home.md) include archived batch documentation for reference only.

## Local development

Follow the [Docker development guide](docs/development/docker.md) to start the portal, Svelte hot reload,
PostgreSQL, Redis, and observability together. This is the supported dev server; the standalone persistent dev
launcher is retired. Python 3.12 or newer is required for Python tests outside Docker.

VS Code users can also use the [Dev Container](docs/development/docker.md#vs-code-dev-container) for
the editor and test tools while running the application stack from a host terminal.

Registration and sign-in use email codes. Configure `PORTAL_SMTP_URL` as an `smtp://` or `smtps://` URL and
`PORTAL_MAIL_FROM` as the sender to deliver mail; without SMTP, the default mailer logs that delivery was skipped,
not the recipient, subject or code. For local testing, `dev_tools/mail_sink.py` catches mail without sending it (see below). An
administrator account is created only after the email listed in `PORTAL_ADMIN_EMAILS` is verified.
Secrets can also be supplied via the corresponding `_FILE` environment variable.
Registration also requires `PORTAL_TURNSTILE_SITE_KEY` and `PORTAL_TURNSTILE_SECRET_KEY` for Cloudflare Turnstile,
unless the explicitly enabled local-development admin is used without keys. Set `PORTAL_BASE_URL` to the hostname
registered for the Turnstile widget.

## Current workflows

- **AGM:** verified, rostered accounts can RSVP, access invitations and check in; online participation requires
  separate identity verification. AGM administrators can view registrations and eligibility,
  download a private registration CSV including accessibility and proxy details, and check a person against
  the roster.
- **Upload storage:** personal uploads share a 15 MB allocation. Clubs start with 1 GiB, growing by 1 GiB for each
  additional approved academic year, capped at 10 GiB. Uploads require an explicitly configured encrypted S3 bucket.
  See [storage deployment](docs/production/Deployment.md#encrypted-direct-to-bucket-files).
- **Senate:** administrators configure seats, inspect applications, run seeded previews and publish the reviewed
  result. Applicants must provide all seating preferences, including explicit "Not interested" choices. Public
  results show names only when the applicant consented. Administrators can see eligibility and
  download the latest published results (including non-public names) as a private CSV.
  Seat configuration is not populated automatically.
- **SABP:** applicants can submit applications and encrypted banking details. Administrators can configure WFNI
  weights, view and export current applications, and manage banking details, including re-verification. The
  weights editor loads the saved configuration, or displays the bundled CSV as an inactive draft until saved. The
  **finance portal** (`/static/finance.html`, role `sap_finance`) is a separate, banking-only surface for the
  financial controller: it lists banking records and, when details fail validation, one click ("Banking failed
  validation") emails the applicant a single-use link to the banking information verification page, where they
  re-enter their details and upload a PDF void cheque (3 MB maximum, checked server-side, encrypted at rest). The
  controller reviews the new details and the cheque (every view is audited) and accepts them. The private
  CSV excludes hardship statements and banking details; it is not a payment export. The committee review workflow
  is enabled by default when the `sap` plug-in is enabled; set `PORTAL_SAP_REVIEW_ENABLED=0` to disable it. There
  is no automatic reviewer assignment; a case with no claims or ratings remains ready, and a decision is blocked
  until the required reviews are reconciled. A global `admin` can access reviewer endpoints through the core
  permission override, but `sap_admin` alone cannot review. This workflow is not a complete committee process.
  Administrators must review and confirm redacted hardship statements. Client-side static redaction and server identifier checks cannot
  guarantee anonymity. Selected living-costs emergency subsidies are prioritized; missing subsidy selections have
  unknown emergency status and need manual follow-up. Disagreements can be resolved with a recorded reason by an
  administrator who is neither the applicant nor a reviewer; this locks the ratings. New review records are encrypted
  at rest; existing plaintext review records are encrypted on their next update. Destroying active banking data does
  not erase backups or database history. A decided application is retained when a new application for disjoint terms
  is submitted; terms covered by a decision cannot be reused. Administrators can manually import a verified
  completed historical decision, terms and ratings into an existing portal application after checking the account
  and source. Overlaps are refused and source references are deduplicated within that account only. Dates are stored
  at midnight UTC because the historical time is unknown; this is not a bulk database import or payment record. Only one application can
  be in progress at a time, and banking information is shared by the account rather than versioned per application.
- **Discussions and voting (opt-in):** enable with `PORTAL_ENABLED_PLUGINS` (they are not in the default profile).
  Members on the roster read and start topics on discussion boards, with live replies. Elections officials run
  yes/no motions, single-choice, approval, ranked-choice and multi-seat STV ballots. Each ballot is sealed,
  recorded (open) or secret. Voters get a receipt they can check against the published, optionally anchored
  record. See [Discussions and Voting](docs/production/Discussions-and-Voting.md).

Roster matching uses the four digits immediately before the final digit, as in the historical masked roster.
The account's last four digits remain separate for recovery. Existing accounts must confirm their registered
student number on the Account screen before they can be roster-matched; the matching digits are encrypted at rest.
Accounts whose numbers are shorter than nine digits cannot currently be matched to this roster format and need
administrator assistance. Historical records still cannot be imported automatically.

In the split-auth deployment, roster upload and student-number confirmation are handled by the authentication service;
the portal queries it for current roster checks and fails closed if it is unavailable. Administrators can upload a
roster from **Admin: roster**. Avoid roster replacement while running seating or reviews: roster updates and program
decisions are not cross-service transactions.

Program administrators can preview and explicitly send a generic status notice to an applicant's verified email.
The notice does not identify the program or contain decision or financial details. A reviewed notice is sent at most once for the same
application revision; failed or interrupted delivery remains unresolved and must be investigated before any new
notice. SMTP must be configured. This is individual messaging, not the historical bulk campaign workflow.

## Code and development

- `src/core/app.py` assembles the portal; `bootstrap.py` constructs shared application infrastructure without
  importing program routers. A module's optional `configure(ctx)` runs before any module's routers are assembled.
- `src/{agm,senate,sabp,clubs,chat,voting}/` contains the live program implementations. Import these packages directly.
- `src/core/routers/` and `src/core/services/` contain shared HTTP modules and services.
- `src/core/audit/` groups the audit log, anchoring and maintenance; `src/core/security/` groups security helpers
  and storage-protection declarations.
- `src/core/access/` contains the shared identity and authorization boundaries; `src/core/plugins/` contains
  plug-in discovery and runtime adapters.
- `src/core/dbstore` contains the storage interface, backends, and encrypted wrapper. Upload services live in
  `src/core/services/uploads/`, with file maintenance workers in `src/core/filesvc/`.
- `src/{agm,senate,sabp}/forms/` contains owner-contributed form definitions. Frontend build outputs are ignored
  under `web/`; run `npm run build` there to build the full portal into `web/.dist/` for source development.
- Set `PORTAL_STATIC_DIR` to serve a different built frontend bundle. The directory must contain `index.html`;
  select a bundle matching the enabled backend programs. Installed core wheels retain a core-only fallback.
- `src/core/mail/` contains live mail delivery and SMTP transport. Generic notices have their own content and
  confirmation flow; the historical bulk campaign tooling is no longer included.
- `web/` contains the shared frontend source and build tooling; its full build is written to `web/.dist/`.
  `web/src/features/` holds shared feature modules (`fees/`, `payments/`, `profile/`), while program frontends
  live in `src/{agm,clubs,chat,sabp,senate,voting}/frontend/`. Session, layout,
  navigation, generic forms, banking status and the live thread panel remain shared; banking status does not block
  general session startup.
- `dev_tools/generators/generate_fake_*.py` generates synthetic form and roster data for testing. Run
  `python dev_tools/generators/generate_fake_data.py` or use `--help` for generator options. Generated exports are not direct
  portal-import files; some required portal fields have no historical equivalent.
- `dev_tools/mail_sink.py` is a local mail catcher (standard library only). The Docker dev stack starts it
  automatically. When running it separately with `python dev_tools/mail_sink.py`, point SMTP at `smtp://127.0.0.1:1025` and read sign-in codes and notices at
  `http://127.0.0.1:8025` (JSON at `/messages?to=ADDR`). `--reject REGEX` bounces matching recipients with 550 to
  exercise failure paths; `--help` lists the other options.
- `PORTAL_DEV_ADMIN=1` seeds a verified account for each enabled role at `<role>@dev-local.test` (for example,
  `admin@dev-local.test` or `forms_editor@dev-local.test`). It also pre-registers three verified applicants with no
  staff roles: `applicant+1@dev-local.test`, `applicant+2@dev-local.test`, and `applicant+3@dev-local.test`.
  The legacy `devadmin@dev-local.test` login still works. Sign-in codes go to the mail sink if `PORTAL_SMTP_URL` is set,
  otherwise the whole message is printed to the server log. The server refuses to start with it unless
  `PORTAL_BASE_URL` is a localhost address, and refuses it with the Firestore store or split auth. While the
  development marker exists in the store, the UI tints the configured colours red and appends `-dev` to the service
  name, even after the setting is removed, so a copied development database is distinguishable.
- [Architecture implementation plan](docs/design/06-architecture-implementation.md) tracks the approved
  reorganization, acceptance criteria, verification, and remaining work. Earlier
  [design documents](docs/design/00-overview.md) are historical proposals, not the current implementation.

The former compatibility imports and worker commands have been removed. Update external integrations:

| Removed path | Current path |
| --- | --- |
| `core.programs.agm`, `.sap`, `.senate`, `.clubs`, `.discussion`, `.voting` | `agm`, `sabp`, `senate`, `clubs`, `chat`, `voting`, respectively |
| `core.modules.clubs` | `clubs.module` |
| `core.anchor`, `core.maintenance`, `core.protection` | `core.audit.anchor`, `core.audit.maintenance`, `core.security.protection` |
| `core.mailer` | `core.mail.live` |
| `core.importing_data`, `core.integrity`, `core.selection`, `core.spec`, `core.verification`, `core.pipeline` | Removed historical batch processing; live roster operations use `core.services.roster` |
| `core.crypto` | `core.dbstore.crypto` |
| `core.identity`, `core.permissions`, `core.role_catalogue` | `core.access.identity`, `.permissions`, `.role_catalogue`, respectively |
| `core.plugin_host`, `core.plugin_runtime` | `core.plugins.host`, `core.plugins.runtime` |
| `core.services.bucket_files`, `.bucket_keys`, `.bucket_refs` | `core.services.uploads.bucket_files`, `.bucket_keys`, `.bucket_refs`, respectively |
| `python -m core.bucket_verify`, `core.bucket_maintenance`, `core.receipt_maintenance` | `python -m core.filesvc.verify`, `core.filesvc.maintenance`, `core.filesvc.quota_maintenance`, respectively |

The unused `core.authsvc.rbac` and `core.authsvc.audit_compliance` modules were also removed; their historical
examples are not part of the current authorization or audit implementation.

Before running tests that start the source portal with its UI, run `npm ci && npm run build` in `web/`.
Run tests with `python -m pytest` (the `pythonpath` and test folder are set in `pyproject.toml`). Live checks
are opt-in; see [dev_tools/integration](dev_tools/integration/README.md) for object storage and observability.
Some integration tests require Node.js. Building a wheel or source distribution from a checkout also requires
Node.js and `npm ci` in `web/` for the core-only frontend fallback; an existing source distribution includes that
fallback. Install only the extras needed for the deployment; see `pyproject.toml` for database, authentication and
observability extras.
To collect coverage, run `python -m pytest --cov --cov-report=term-missing`. Add `--cov-report=xml` or
`--cov-report=html` to write a file report.

Financial profile banking is stored separately from user profiles, linked by UUID. Stripe-hosted Checkout
collects payments against staff-created orders; it does not process bursary payouts. Install `.[payments]` and
configure `PORTAL_STRIPE_SECRET_KEY` and `PORTAL_STRIPE_WEBHOOK_SECRET` to enable collection.
See [financial profiles and payments](docs/production/Applicant-Portal.md#financial-profiles-and-payments) for API,
webhook, migration and access-audit details.

The generated-user integration test creates synthetic accounts in an isolated in-memory app, verifies them, and
exercises AGM registration, pagination, check-in and export. It uses 24 users by default; for a larger repeatable run:

```sh
UTSU_FAKE_USER_COUNT=210 python -m pytest tests/devtools/test_generated_user_load.py -q --durations=1
```

The count can be set from 1 to 2000. This sequential, in-process correctness test disables authentication
rate-limiting and uses an in-memory mailer; it is not a concurrency, network, production-database, or capacity
benchmark. It never writes users to a deployment or sends email. Other generated historical-form tests cover
selected Senate and SABP processing; the generated CSVs are not general-purpose portal imports.
