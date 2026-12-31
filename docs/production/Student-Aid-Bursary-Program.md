# Student Aid Bursary Program (SABP)

This page describes the current portal surfaces. The archived page documents the retired batch processor and is
not an operating guide: [historical SABP batch reference](archive/Student-Aid-Bursary-Program.md).

For identity, deployment, and shared banking details, see the [README](../README.md), [Applicant Portal](Applicant-Portal.md),
and [Deployment](Deployment.md).

## Applicant workflow

Enable the optional `sap` plug-in (the SABP program identifier) in `PORTAL_ENABLED_PLUGINS`. Verified applicants
can open **Apply for a bursary** and **Banking information** from the portal. The application records requested
terms, enrolment, income and expenses, requested amount, bursary stream/subsidies, financial circumstances,
hardship statement, contact email, and consent. Only terms and choices in the currently deployed form are
available; the form may be updated between cycles.

The portal enforces one active application per account. After a recorded decision, an applicant may submit for
different terms; terms already covered by a completed decision cannot be reused. Administrators can import
completed historical decisions after confirming the account. A historical record alone is not an active
application and does not enable banking or create a disbursement.

Banking details are held in the shared encrypted financial-profile service, separate from the application answers.
The applicant can view banking status without seeing the stored account number. Staff can request banking
re-verification, and the applicant receives a single-use link to resubmit details and a void cheque. Banking
changes and reads are audited; see [financial profiles and payments](Applicant-Portal.md#financial-profiles-and-payments).

## Administration and finance

| Role | Main surface |
|---|---|
| `sap_admin` | Application list/export, WFNI weights, review setup and decisions, banking administration |
| `sap_reviewer` | Assigned or available application reviews |
| `sap_finance` | The separate `/static/finance.html` banking-only portal |

The application CSV is an administrative report, not a payment file. It excludes hardship statements and banking
details. Do not treat a recorded award as a disbursement; the portal does not execute bursary payouts.

The `sap_finance` surface is restricted to banking operations. When details fail validation, finance can notify
the applicant to submit replacement details and a PDF void cheque. Finance reviews the returned details and
cheque before accepting them. Cheque access and other financial-profile operations are audited.

## Committee review workflow

The entire SABP program is experimental, and this review workflow is not a complete committee process. The
workflow is enabled by default when the `sap` plug-in is enabled; set `PORTAL_SAP_REVIEW_ENABLED=0` to disable
it. Applicants can still submit applications while review is disabled.

When enabled, `sap_admin` configures and saves valid WFNI scoring weights, starts a review for an eligible
application with complete scoring inputs, and manually prepares the hardship statement for reviewers. Automatic
redaction is only an aid: the administrator must inspect the text for identifying details before confirming it.
Reviewers must have the `sap_reviewer` permission and cannot review their own application or a roster-linked
conflict. The default is two distinct ratings on a 0–5 scale; an administrator may increase the required count
up to five. A rating spread of two or more requires an independent administrator to resolve the disagreement
with a reason. A decision is available only after the required reviews are reconciled; the award cannot exceed
the request, and a rejection must have an amount of zero.

At least two distinct reviewer ratings are required by default. Reviews are not assigned automatically: with no
claims or ratings, a case remains `ready`, and the decision endpoint rejects a decision until the required reviews
are reconciled. A `sap_admin` can grant the `sap_reviewer` role to verified committee members and assign them;
reviewers can also claim available cases. A `sap_admin` role alone does not grant review access. The global
`admin` role bypasses ordinary permission checks and can call reviewer endpoints, but this does not automatically
staff or advance a committee review.

Reviewer permission is checked on each reviewer API request. Removing the role immediately blocks that
reviewer's further API access, but does not remove their stored review record. An unrated claim remains reserved
for up to 48 hours; after it expires, another reviewer can claim that slot. A rating already submitted remains
counted even if the reviewer later loses the role.

The WFNI score is a decision aid, not an award decision. Living-costs applications with the expedited emergency
subsidy are prioritized in the review queue. If the subsidy field is missing, emergency status is unknown and
requires manual follow-up. These workflow constraints do not replace the program's approved committee policy.

## Data handling and limits

Applications can contain sensitive financial and hardship information. Restrict application, review, and CSV
access to assigned roles. Financial collection access is audited; banking numbers and cheque payloads are
encrypted at rest and kept separate from application exports. These safeguards do not make static redaction
reliable, erase database backups, or provide payment reconciliation.

Historical processing utilities and their generated CSVs are not automatically compatible with the migration
format. See the archive for historical batch details, and use the current [Deployment](Deployment.md) and
[Applicant Portal](Applicant-Portal.md) pages for supported operations.

The experimental **Historical application migration** section previews a CSV and requires an administrator to
confirm each account and import each row individually. Unmatched, conflicting, self-linked and invalid rows are
held. The administrator must independently verify each candidate; a match is not proof of identity. The upload
is processed in memory rather than retained as a batch. Original row values are encrypted in the imported
historical record; historical banking values are never used as current banking information.

The admin-only preview API, `POST /api/admin/sap/history/preview`, validates a CSV without importing or
storing it. Send JSON with a `csv` string of at most 1,000,000 characters and at most 1,000 records. Required
headers are `source`, `email`, `student_number`, `terms`, `decision`, `awarded_amount`, and `decided_on`.
Exports are limited to 100 columns and 10,000 characters per cell; each unique source is limited to 200
characters, and each row may have at most 10 distinct terms of at most 100 characters each.
Supply an email or a 7–10 digit student number (or both); if both are provided, they must match the same
account. Separate terms with semicolons, use `approved` or `rejected` for the decision, a non-negative decimal
amount of at most $1,000,000 with no more than two decimal places (zero for a rejection), and a non-future ISO
decision date. Additional columns may contain original answers. Optional `payment_status`, `payment_date`,
`payment_amount` and `payment_reference` columns record a past-payment note only when all are provided and the
status is `paid`; an approval alone never implies payment. The preview response contains candidate account
details and validation errors but does not confirm links or create history. Use synthetic data for testing;
keep real exports in approved secure storage.

Each import reserves its source reference and is committed separately, not as an atomic batch. Re-upload the
same CSV and retry a row after interruption; an already-imported row will not be added again. If a row or
account changed, preview again. A source reserved for a different account or changed record remains held for
administrator investigation. Import requires a backend that explicitly guarantees atomic document creation.

### Testing the historical preview locally

1. Start the local stack as described in [local development](../docs/development/docker.md), with `sap` enabled.
   Create a verified synthetic applicant with an email different from the administrator's.
2. Authenticate as an administrator with SABP application access. Set `PORTAL_BASE_URL` to the local portal
   URL and `PORTAL_TOKEN` to that administrator's bearer token in a private shell.
3. Replace `applicant@example.test` below with the synthetic applicant's email and run:

   ```sh
   curl -sS "$PORTAL_BASE_URL/api/admin/sap/history/preview" \
     -H "Authorization: Bearer $PORTAL_TOKEN" -H 'Content-Type: application/json' \
     --data '{"csv":"source,email,student_number,terms,decision,awarded_amount,decided_on\nexample-1,applicant@example.test,,Fall 2020,approved,100.00,2020-12-01\n"}'
   ```

4. Confirm the response reports the applicant's candidate ID, no row errors and `"import_available": true` on
   the supported local store.
   Repeat with an unknown email, an undecided row, or two identical sources; each affected row must report an
   error. A preview never creates an application, imports a decision, or produces a payment. Alternatively,
   upload the same synthetic CSV in the SABP administrator screen, review the candidate and explicitly confirm
   its import. Verify the applicant sees the historical decision but has no active application or banking access.
5. To run the automated migration and existing portal tests, use
   `python -m pytest tests/sap/test_historical_preview.py tests/sap/test_sap_portal.py -q --no-cov`.
   Payment reconciliation and an operational EFT export cannot currently be tested in the portal.
