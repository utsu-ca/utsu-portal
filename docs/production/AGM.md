# AGM registration and attendance

This page describes the live portal workflow, not the retired CSV RSVP processor. For account setup, roster
management, and deployment, see the [README](../../README.md), [Applicant Portal](Applicant-Portal.md), and
[Deployment](Deployment.md).

## Enablement and roles

The AGM is an optional program plug-in. Enable `agm` in `PORTAL_ENABLED_PLUGINS`; enable `agm_verify` as well
for online identity review. `agm_verify` depends on `agm`. The portal's roster and verified-account requirements
still apply when the plug-ins are enabled.

| Role | Portal capability |
|---|---|
| `agm_admin` | View registrations, check roster matches, and download the registrations CSV |
| `agm_id_reviewer` | Review online-attendance ID submissions |
| `checkin` | Check in attendees and view attendance |

Grant only the roles needed for each task. The registrations CSV contains personal information, including
accessibility and proxy details; handle it as a restricted report.

## Member RSVP

A verified member who is currently on the student roster can submit the `agm_rsvp` form from the AGM page.
It records the chosen attendance mode, division, optional pronouns and accessibility needs, and whether the
member is voting by proxy (with the proxy holder's name when selected). The form also asks the member to confirm
their eligibility. Administrators can review registration status and roster-check results in **Admin mode →
AGM → Registrations and roster**.

The invitation panel displays an in-person QR code for a registered attendee. The QR payload is the attendee's
portal UUID; it is for check-in, not a public attendee list. Check-in staff can scan it or enter the UUID in the
check-in screen. The server still verifies the attendee's account, roster membership, and RSVP. Repeat scans are
reported as already checked in.

## Online attendance

Online attendees must complete a separate manual ID check; account activation is not a substitute:

1. The online registrant opens the AGM invitation panel and captures a fresh face photo and student ID photo with
   the displayed challenge phrase.
2. An `agm_id_reviewer` compares both images in the online ID review queue. The reviewer must not decide their
   own submission. They either approve it or request new photos with instructions.
3. Approved online access expires after the configured grant lifetime (12 hours by default). Once approved or
   rejected, the submitted images are deleted. Automatic approval is not available.
4. The attendee uses the AGM invitation panel to start the configured Zoom sign-in. The Zoom URL and SSO client
   settings must be configured; see [Deployment](Deployment.md#configuration) and the AGM section of the
   [README](../../README.md).

The challenge phrase helps reviewers assess a fresh capture; a photo and phrase are not cryptographic proof of
liveness. Reviewers make the decision.

## Administration and privacy

`agm_admin` can inspect registrations, check a name/student number/division against the roster, and export the
registration CSV. `checkin` staff use the standalone check-in screen and can view the paginated attendance list.
The attendee name, optional pronouns, and proxy indicator are shown at check-in. Use the portal's status notice
flow for individual generic notices; it is not a bulk email campaign.

Roster matching depends on the current roster service. In a split-auth deployment, roster-dependent operations
fail closed if that service is unavailable. Avoid replacing the roster while running AGM administration; see
[Applicant Portal](Applicant-Portal.md#identity-and-accounts).
