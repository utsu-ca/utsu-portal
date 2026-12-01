# Fee opt-outs and refunds

The core `fees` module (`src/core/modules/fees.py`) tracks optional fees that members may opt out of, and refunds of
fees already paid.

## Windows
Opt-outs open once for each session, in Toronto time:

| Window | Default | Covers |
| --- | --- | --- |
| `fall` | September | Fall-Winter session (`fall:<year>`) |
| `summer` | May | Summer session (`summer:<year>`) |

Admins change the opening month and length (in months) per window; the two windows may not overlap and each must fit
inside one calendar year.

## Roles
- `fees_admin`: manage fees, windows, expected headcounts and levy groups; also sees every levy group.
- `fees_finance`: work the refund queue and read payout banking details (each read is audited).
- `levy_group`: view the groups they are a member of (membership is set by an admin on the levy group).

## Flow
1. Admin adds fees (amount per session, refundable or not, optional levy group).
2. While a window is open a rostered member opts out at **Profile > Fee opt-outs**. Ticking "already paid" requests a
   refund, which needs banking information in the shared financial profile (`financial_profiles`).
3. Finance works **Fee refunds** (see below). Members may withdraw an opt-out until the window closes or it is decided.
4. Levy groups see opt-outs, and per fee: gross levy (headcount x amount), confirmed net (opt-outs plus approved and
   paid refunds), and predicted net (pending refunds assumed granted). Headcount is set per session by an admin, else
   taken from the imported roster.

## Refund payouts and emails
`refund_requested` → `refund_approved` (payout confirmed) → `refunded` (payout sent), or `denied`. Finance pays outside
the portal and records it here. Each step emails the member with a link to `#fee-optouts`:

| Step | Route (`/api/finance/fees/refunds/{id}/...`) | Live template |
| --- | --- | --- |
| Approve / deny (deny needs a reason, which is emailed) | `POST decision` | `fee_refund_approved` / `fee_refund_denied` |
| Payout sent (optional payment reference) | `POST payout` | `fee_refund_sent` |
| Payout returned by the bank: back to approved, banking re-verified | `POST payout/returned` | `fee_refund_banking_reverify` |

The decision is saved before the email is sent, so an email problem never undoes it. The outcome (`sent`,
`not_configured`, `unknown`, `no_email`) is kept in the request's `emails` and shown in the queue, alongside the email
service's own `email.*` audit entries.

## Incorrect banking information
A payout can only be sent while the member's banking is `on_file`. For unpaid refunds, finance (`fees_finance`, no
profile-finance role needed) uses the shared core banking operations (`BankingOperations` in
`src/core/services/banking.py`):

- `POST banking/reverify`: "Banking details are incorrect". The member is emailed a single-use 48-hour link to re-enter
  their details with a void cheque. The payout is held meanwhile; sending again issues a new link.
- `GET banking/pending`, `GET banking/cheque`, `POST banking/accept`: compare the replacement with what is on file,
  read the void cheque and accept it, which puts the banking back `on_file` so the payout can go out.

If finance destroyed the details, the member submits new ones themselves from their financial profile, which puts the
banking back `on_file` (the overwritten destruction stays in the audit log). Members can still request refunds while
their banking is being re-verified, and **Fee opt-outs** tells them why a
refund is on hold. Every banking read and change is audited under `fees.*` with the request id.

Amounts are snapshotted onto each opt-out, so later price changes do not rewrite past sessions.
