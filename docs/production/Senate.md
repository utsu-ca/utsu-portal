# Senate applications and seating

This page describes the current portal workflow. The previous CSV-import and command-line seating process is
retained in [the archive](archive/Senate-and-Seating.md) for historical reference only.

For sign-in, roster, and deployment details, see the [README](../../README.md), [Applicant Portal](Applicant-Portal.md),
and [Deployment](Deployment.md).

## Applications

Enable the optional `senate` plug-in in `PORTAL_ENABLED_PLUGINS`. A verified member can apply or edit their
application from the Senate page. The form collects division, college/faculty, year of study, seat type, a
candidate statement, experience, delegated-applicant status, consent to public name listing, and a preference for
each available constituency.

Every preference is required. Applicants must explicitly choose a preference level or **Not interested** for
each constituency; a missing or invalid preference prevents seating from running. The submitted membership
record is retained with the application. Seating eligibility requires a verified account and a current membership
record or positive current roster check; rejected applications are excluded.

The `senate_admin` role provides access to applications and seating administration. Seat counts are not seeded
automatically: an administrator must configure them before a seating run.

## Configure, preview, and publish

1. In **Admin mode → Senate → Administer seating**, configure the available constituencies and seat counts.
   `Faculty/College` seats require a division; other constituencies must not have one. Duplicate constituency and
   division rows are rejected, and the total configured seat count cannot exceed 500.
2. Save the configuration, choose an integer seed, and request a preview. The preview includes seated and
   unseated applicants, unfilled seats, and the input hash.
3. Review the preview before publishing. If application, roster, or seat inputs change, the preview becomes stale
   and must be run again. Publishing rechecks the input hash and stores a new version in the publication history.
4. The public Senate page displays the latest published result. Administrators can inspect earlier versions and
   download a private CSV for the latest published version.

The seeded algorithm uses delegates for their division's Faculty/College seats first. It then fills ranked seats
by preference priority, places eligible remaining applicants into unfilled Faculty/College seats through their
General Member preference, and uses General Member seats for the remaining eligible pool. Each applicant can
receive at most one seat. Seeded tie-breaking makes a run repeatable for the same inputs and seed; it does not
guarantee a seat.

Applicants can consent to having their name listed if seated. Public results show a name only when that consent
was given; otherwise they show that the seat is filled. The administrator CSV includes names and should be
handled as a restricted report.
