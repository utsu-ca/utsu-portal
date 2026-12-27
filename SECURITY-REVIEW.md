# Security and Code Review Findings

**Review date:** 2026-11-18
**Scope:** Repository-wide security review and code review. Findings below are reported, not remediated.

## Security findings

| # | Severity | File | Lines | Finding | Confidence |
|---|---|---|---|---|---|
| 1 | 🟠 HIGH | [src/core/programs/agm/verify.py](src/core/programs/agm/verify.py) | 84–90, 97–111 | When AGM verification mode is `auto`, submitting any decodable face and ID images grants access without identity or liveness verification. This bypasses the ID-verification gate for online registrants. | 9/10 |
| 2 | 🟡 MEDIUM | [deploy/k8s/portal.yaml](deploy/k8s/portal.yaml), [deploy/k8s/auth.yaml](deploy/k8s/auth.yaml), [deploy/k8s/maintenance-cronjob.yaml](deploy/k8s/maintenance-cronjob.yaml) | 16, 16, 22 | The manifests use the mutable `:latest` image tag. A modified image published under that tag can run with mounted production secrets. The manifests comment that production deployments should pin by digest, but do not enforce it. | 9/10 |

### Recommendations

1. Do not grant the AGM verification approval automatically without a real identity/liveness check; require reviewer approval otherwise.
2. Pin all Kubernetes workloads to the same immutable image digest and verify image signatures or attestations during deployment.

## Review update: 2026-12-27

**Scope:** Current workspace, with emphasis on the changed frontend branding/theme code, Docker deployment configuration, test status, and documented migration backlog.

### Security findings

| # | Severity | File | Lines | Finding | Confidence |
|---|---|---|---|---|---|
| 3 | 🟡 MEDIUM | [docker-compose.yml](docker-compose.yml) | 35 | The local Compose deployment disables HSTS unconditionally via `PORTAL_HSTS=0`. If the stack is exposed behind HTTPS, clients receive no Strict-Transport-Security policy and downgrade protection is weaker. | 8/10 |

### Recommendations

3. Remove `PORTAL_HSTS=0` or set it to `1` for public HTTPS deployments. Keep HTTP-only development bound to loopback and preserve HSTS in production.

### Code review findings

| # | Severity | File | Lines | Finding | Confidence |
|---|---|---|---|---|---|
| 1 | HIGH | [web/src/components/Sidebar.svelte](web/src/components/Sidebar.svelte) | 12 | In development mode, the mobile top bar can show both a logo and a long `-dev` service name. At narrow widths, this can push or overlap the menu button and remove access to navigation. | 8/10 |
| 2 | MEDIUM | [web/src/app.css](web/src/app.css) | 31-49 | The development treatment is subtle in a desktop collapsed sidebar and in standalone pages, where the sidebar name and footer may not remain visible. This reduces the risk signal for an operator working against a configured production-like theme. | 7/10 |

### Recommendations

1. Constrain and truncate mobile branding, reserve fixed space for the hamburger control, and ensure the menu control remains visible at 320px and narrower.
2. Add a persistent, prominent development-environment indicator that does not depend on sidebar or footer visibility.
3. Cover mobile and load-order theme behavior with focused tests, including repeated `markDevLocal()` calls and repeated `applyTheme()` calls.

### Verification

- Frontend tests: 32 files passed; 191 tests passed.
- Core-only frontend build: succeeded.
- An initial Jest-style test invocation was rejected because Vitest does not support `--runInBand`; the suite passed after rerunning as `npm test`.

### Documented work still outstanding

The repository explicitly identifies production aid-cycle limitations that should remain blockers until completed:

- SABP committee review remains experimental and disabled by default.
- Bulk historical application migration is not implemented.
- Payment reconciliation and EFT export are not implemented.
- Do not rely on the current system for a production aid cycle.

Source: [README.md](README.md).

## Code review findings

| # | Severity | File | Lines | Finding | Confidence |
|---|---|---|---|---|---|
| 1 | HIGH | [src/core/programs/voting/plugin.py](src/core/programs/voting/plugin.py) | 286–315, 417–443 | Ballot tallying snapshots votes before storing the immutable result record, while an in-flight cast can write its vote, check the still-unrecorded ballot, and return success. If those operations interleave, the published record can omit an acknowledged vote. The closing grace period does not synchronize in-flight casts. | High |
| 2 | MEDIUM | [src/core/static/index.html](src/core/static/index.html), [web/src/lib/views.js](web/src/lib/views.js), [Dockerfile](Dockerfile) | 3; 7; 14 | The source registers the admin content editor, but the committed static entrypoint still loads an older bundle. Since the Docker image copies the committed static assets without building the web client, deployments can omit the editor. | High |

### Recommendations

1. Synchronize vote admission with ballot finalization and freeze the record only after all admitted casts have completed.
2. Rebuild and commit the static client bundle after frontend changes, or build it as part of the image pipeline.
