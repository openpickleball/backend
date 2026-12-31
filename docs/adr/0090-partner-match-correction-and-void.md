# 0090. Partner correction and void of its own matches

- Status: Accepted
- Date: 2026-12-03
- Amended by: [ADR 0135](0135-webhook-events-outbox.md) (#85: the webhook outbox exists, and the correction and the void send `match_corrected` and `match_voided` for it)
- Amended by: [ADR 0128](0128-approved-apps-submit-matches-directly.md) (#553: an app corrects or voids its own direct match while it has direct authority, not Event authority; #558: not in its trial, and its correction of a disputed one is pending)
- Amended by: [ADR 0179](0179-optional-start-time.md) (issue #941: a correction may give the start time)

This answers issue #33 and the notes #269 and #327 left on it.

## Context

Platforms fix mistakes in the matches they submit (#32, ADR 0085). The Ledger is append-only (hard rule 3): a match is never edited in place, and a change voids it. #327 removed the old `workflow.void_match`, because nothing called it and it let the submitting application void a disputed match with no reason, even after its Organizer was unverified or its grant was removed. Its note asks this issue to build the void again with the dispute rules of ADR 0034.

## Decision

- Two operations on `partner_router` (`apps/matches/api.py`), each with `PartnerAuth` for `matches:write` and `partner_throttle`: `PATCH /api/v1/partner/matches/{code}` (`update_partner_match`) and `DELETE /api/v1/partner/matches/{code}` (`void_partner_match`).
- Only the application that submitted the match reaches them, and only while the Event's Organizer owns or grants it (`own_matches`, as the reads) and is verified (`can_submit_for_event`). Any other match, an unknown or malformed code, and a match after the grant is removed or the Organizer is unverified all get the same 404, before any body field is resolved. A PATCH also needs the consent of each Club the match names (`can_create_match`, as for any correction): `edit_match` checks it after the players resolve, and without it the PATCH is the same 404, while the read and the DELETE still work. After the first 404 checks, a voided match gets 409 before the reason, the players, or the scores are checked. The issue also named Organizer members and Club admins; Club admins have no match authority (ADR 0021), and members have their own first-party operations, so only the application path is built here.
- PATCH corrects the match through `workflow.edit_match`: the match is voided and a Correction with a new OPEN Code references it (`corrects`), and the answer is that Correction (200, `SubmittedMatchOut`). The read of the old code names it as `correction`.
- PATCH takes `PartnerMatchCorrectionIn`: the submission format's match fields without `external_id`, `event`, and `club`, which a Correction keeps (ADR 0013). `played_on`, `format`, and the games are required. A team left out, or null, keeps the stored match's players for that team, so a partner can correct a match whose player OPEN no longer shares with it (an Account deleted or deactivated, ADR 0048 lets a correction keep that player). A `location`, `scoring_type`, `game_target`, `event_label`, or `bracket_label` left out keeps the stored match's value, and a missing `best_of` is inferred from the games, as for `correct_disputed_match`. `played_at` stays when the date stays and is cleared when it changes, and `sequence` stays. A body that repeats the match still makes a new Correction. Players resolve by the submission's rules for the stored Event (`resolve_correction`), so a platform player ID resolves only through that Event's Organizer. The correction is validated and checked for duplicates like a submission (422, 409).
- DELETE voids the match through the new `workflow.void_match`, and the row stays (204). Its body is optional: none, `{}`, or `{"reason": "..."}` (`PartnerMatchVoidIn`). The reason is never taken from the query string, which reaches access logs.
- `void_match` checks `permissions.can_void_match` first: an actor `can_change_match` allows that has event authority over the match's Event now, and, for an Account, no Player in the match's correction chain. A disputed match goes through `resolve_dispute` with outcome voided, so it needs `settles_dispute` and a reason. Any other match takes no reason. It takes the acting Account, the Event row's share lock, the lineup lock, the row lock, then the Organizer row's share lock, the order `edit_match` uses, and checks the rule again under them. `resolve_dispute` now takes the same locks and checks `settles_dispute` again under them, so a grant removal or an unverify that commits meanwhile refuses a settlement, on the first-party operation too.
- A disputed match needs a reason on both operations: none is a 422 on `body.reason` (`reason_required`). An application that cannot settle it (its Organizer is in its trial, or it is a trial match, ADR 0064) gets 409: the players settle it. A reason on any other match is a 422 on `body.reason` (`reason_refused`). A voided match gets 409. Both reason texts are fixed.
- Voiding a counting match sends `match_changed` once with `change=void` and records one `match.void` with the application as actor. A correction records one `match.edit`, and a disputed void one `dispute.outcome` with the reason.
- The webhook events `match.updated` and `match.deleted` belong to #85, which has no outbox yet. These operations send the existing signals, which #85 hooks.

## Consequences

- A partner cannot change a match after its Organizer removes its grant or is unverified, though it could before. This is the rule the reads already follow.
- A correction never changes the Event, the Club, or the `external_id`. A partner that recorded a match under the wrong Event voids it and submits a new one, with a new `external_id`: an id stays used by a voided match.
- A partner with a dispute it cannot settle during its Organizer's trial waits for the players or the dispute period.
- `void_match` is a single-match void again, but only under `can_void_match`. No moderator or Club admin passes it as such.

## Alternatives considered

- PUT instead of PATCH: rejected, since a Correction keeps fields the body cannot change.
- The reason in a query parameter on DELETE: rejected, since free text there reaches access logs.
- 200 with the voided match on DELETE: rejected for 204, as the repository's other DELETE operations answer; the read shows the voided match.
