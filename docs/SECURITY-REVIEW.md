# Security and Code Review Findings

**Review date:** 2026-12-27
**Scope:** Current workspace, with emphasis on the changed frontend branding/theme code, Docker deployment configuration,
current deployment risks, test status, and the documented migration backlog.

## Findings

| # | Severity | Area | Finding | Confidence |
|---|---|---|---|---|
| 1 | MEDIUM | Kubernetes deployment | [portal.yaml](deploy/k8s/portal.yaml), [auth.yaml](deploy/k8s/auth.yaml), and [maintenance-cronjob.yaml](deploy/k8s/maintenance-cronjob.yaml) use the mutable `:latest` image tag. A replacement image under that tag can run with mounted production secrets. | 9/10 |
| 2 | LOW | Frontend development marker | The collapsed desktop sidebar hides both the `DEV LOCAL` badge and service name. The theme tint and footer still identify the environment, but the sidebar badge is not visible until expanded. | 10/10 |

## Remaining deployment risk

Pin all Kubernetes workloads to the same immutable image digest and verify image signatures or attestations during
deployment. The mutable-tag warning applies even though the default manifests include comments recommending digest pinning.

## Verification

- Frontend: 32 test files passed; 191 tests passed.
- Core package-layout and portal tests passed.
- The focused generated-user test passed.
- The full frontend build passed and rebuilt [src/core/static](src/core/static).
- Voting: `tests/voting/test_voting.py` passed (16 tests) on 2026-12-27.

## Documented work still outstanding

The repository explicitly identifies production aid-cycle limitations that remain blockers:

- SABP is an experimental program; its committee-review workflow is enabled by default.
- Bulk historical application migration is not implemented.
- Payment reconciliation and EFT export are not implemented.
- Do not rely on the current system for a production aid cycle.

Source: [README.md](README.md).
