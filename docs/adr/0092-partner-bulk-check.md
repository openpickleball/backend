# 0092. Checking a partner bulk request without recording it

- Status: Proposed
- Date: 2026-12-03
- Amended by: [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md) (#459: no setting hides a player's confirmed matches any more)
- Amended by: [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) (#535: a player aged 13 to 17 is checked and named like an adult)

This answers issue #296. It builds on ADR 0091 (the partner bulk request) and keeps ADR 0011's duplicate rules and ADR 0085's check order.

## Context

Platforms show organizers a review screen before a batch is sent: which matches can be submitted, and why the others cannot. Some answers only OPEN has: whether each platform player ID has a confirmed link (#82), whether the application may submit for the Event's Organizer, and whether a match is already in the Ledger. Today a platform learns them only by submitting. Several rules constrain a check:

- It must give the bulk request's answers, reasons included, so the two cannot drift apart. The issue asks for one shared function, not a copy of the checks.
- Amended by: [ADR 0148](0148-repeat-matches-on-one-day.md) (issue #712: two items with different external IDs and the same teams, date, and scores both pass)
- It must not be built by running `record_match()` and rolling back: that takes the advisory locks, issues OPEN Codes, and runs signal receivers, which may queue work.
- It must write nothing and take no advisory lock.
- A refused application must learn nothing a refused submission would not (ADR 0085), and a duplicate names a code only under ADR 0011's rule.

## Decision

- **One operation.** `POST /api/v1/partner/matches/bulk/check` (`check_partner_matches_bulk`), with `PartnerAuth` for `matches:write` and `partner_throttle` only. The scope is `matches:write`, not `matches:read`: the check answers questions only a submitter may ask.
- **The bulk body.** It takes `PartnerBulkSubmissionIn`, so 0 or more than 100 matches is the same fixed-text 422 on `body.matches` (ADR 0091), not the 400 the issue wrote.
- **The same steps.** Each item is parsed, then `check_partner_submission` (the Event, the authority check before any Player, Club, or link is read, then resolution with the application's resolver), then `record_match()`'s own checks in its order: `check_match_submission` (through `submission_format.check_submission`), then `check_duplicates`. `check_submission` and `record_submission` build `record_match()`'s arguments with one function, `_match_kwargs`. `check_duplicates` (in `apps/matches/services.py`) holds `record_match()`'s duplicate lookups in its order: the external id, then the exact duplicate, through `duplicate_error`. `record_match()` calls it under its locks, with `may_confirm` set when it may confirm a pending match. Then the exact duplicate (any status but voided) is returned, and `record_match()` confirms it if it is still pending, returns it if this submitter already confirmed it, and else raises `duplicate_error`. The check calls it without the locks and with `may_confirm=False`. A test pins that both call it. A failure gets the bulk request's body through `error_body`, located the same way. A bulk request never confirms a pending match (ADR 0036), so the check never needs that path. A near duplicate passes, as the bulk request records it with a flag.
- **Repeats within the request.** An item whose stored `external_id` or fingerprint equals that of an earlier item that passed (`UnrecordedMatches`, passed to `check_duplicates`) fails with the kind the bulk request gives (`duplicate_external_id` on `external_id`, or `duplicate_match` on `match`), with no `existing_code`: the earlier match is not recorded, so it has no code. This is the one documented difference from the bulk request, which names the code it just issued. A repeat of an item that failed is checked on its own, as in the bulk request.
- **Read-only.** Every check runs inside one `transaction.atomic()` block that first runs `SET LOCAL transaction_read_only = on` and is always rolled back. Postgres refuses any write and any row lock in it, so a later change that made a check write fails with a server error instead of writing. Nothing is written, so the rollback undoes nothing.
- **No advisory lock.** Postgres allows `pg_advisory_xact_lock` in a read-only transaction, so the setting does not stop one. The check takes none because it never calls `lock_draft` or `record_match()`. A test scans the check's SQL for advisory and row locks.
- **The throttle counts the request once,** like a bulk request (ADR 0091).

## Consequences

- A pass is advisory. No lock is taken, so between the check and the submission another submission can land first, the Organizer can be unverified or remove its grant, a link can be removed, an Event's dates can change, and a player can delete their Account. The partner guide says so, and the submission's own answer is the one that counts.
- The check costs about what a bulk request's reads cost, with no writes. It counts against the same throttle budget as a submission.
- Players aged 13 to 17, and players whose birth year and month were removed, pass as in a submission. The answer names only external IDs and, for a duplicate the application may know, a match code.
- A check in a request with `ATOMIC_REQUESTS` or inside another transaction runs in a savepoint; the setting ends with that savepoint. OPEN does not set `ATOMIC_REQUESTS`. This reset at a savepoint's end is particular to `transaction_read_only`: other `SET LOCAL` settings, such as ADR 0088's `statement_timeout`, last until the whole transaction ends.
- **Accepted risk: the check reveals whether a stored match exists** (owner decision on #296, 2026-12-03). The check answers whether a match with these players, date, and scores exists. It answers for stored matches of any submitter. That includes players' pending self-reports, matches in other Organizers' Events, matches with players aged 13 to 17, and matches hidden by `match_history_visibility`. It names no code unless the application may know it. A check that finds nothing records nothing and is not audited, so an application can ask this quietly. One request may test up to 100 candidate matches and counts once against the throttle, as a bulk request does (ADR 0091). This is accepted because:
  - A real submission already answers the same question.
  - The answer names a code only under ADR 0011's rule.
  - Asking needs Event authority: an approved application of a verified Organizer, which moderators can suspend or revoke. It also needs the exact players, date, and scores, with a date within the Event's dates.
- A test runs the check and then the bulk request on the same fixtures and compares them item by item, and another counts the rows of every table, the on_commit callbacks, and the signals around a check.

## Alternatives considered

- **Run `record_match()` and roll back.** Rejected by the issue: it takes advisory locks, issues OPEN Codes, and runs signal receivers.
- **A `dry_run` flag on the bulk endpoint.** Rejected: one operation would have two answer shapes and two meanings for a 200, and a client that dropped the flag would record matches.
- **Name the earlier item in a repeat** (by its index). Not done: the bulk request's body has no such field, and the item's `external_id` already lets the partner find it.
- **400 for over 100 matches**, as the issue wrote. Rejected for 422, as in ADR 0091.
