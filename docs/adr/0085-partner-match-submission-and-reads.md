# 0085. Partner match submission and reads of its own matches

- Status: Accepted
- Amended by: [ADR 0090](0090-partner-match-correction-and-void.md) (two more operations: `PATCH` and `DELETE /api/v1/partner/matches/{code}`, the correction and void of the application's own match)
- Date: 2026-12-01
- Amended by: [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) (#535: the partner sharing rule no longer needs 18 or older: a player aged 13 to 17 is named like an adult)
- Amended by: [ADR 0128](0128-approved-apps-submit-matches-directly.md) (#553: a submission with no Event is checked against the app's direct authority in place of Event authority; the reads cover the app's direct matches)
- Amended by: [ADR 0133](0133-matches-older-than-30-days-are-refused.md) (issue #594: a retry more than 30 days after the match was played gets `too_old`, not the earlier answer)
- Amended by: [ADR 0148](0148-repeat-matches-on-one-day.md) (#712: two external IDs are two matches, also with equal scores; 200 now answers only the repeat of a submission that confirmed a player's report earlier; a report told again never holds a partner's match)

This answers issue #32. The issue comments left several choices to it: how to tell a partner that its submission confirmed a pending match, the order of the checks, and what a partner's 409 shows (ADR 0011, ADR 0015).

## Context

An approved Partner Application submits matches in the open submission format (#80) and reads them back to see when one stops counting (#72). `resolve_submission()` runs before `record_match()`'s permission check, so on its own it would tell any caller whether a Player, Club, or platform player ID link exists, players aged 13 to 17 included (ADR 0009). `record_match()` may also confirm an existing pending self-reported match instead of creating one (ADR 0013), and that match does not carry the application's `external_id` or Event.

## Decision

- Three operations on `partner_router` (`apps/matches/api.py`), mounted at `/api/v1/partner/`, each with `PartnerAuth` and `partner_throttle`: `POST /partner/matches` (`submit_partner_match`, `matches:write`), `GET /partner/matches/{code}` (`get_partner_match`, `matches:read`), and `GET /partner/matches` (`list_partner_matches`, `matches:read`).
- The submission checks run in this order: the body (422); the Event by its code (an unknown or malformed code is a 422 `unknown_event` on `body.event`, and nothing else is looked up); the application's authority for that Event (`permissions.can_submit_for_event`; a refusal is the 403 `forbidden` with fixed text, before any Player, Club, or platform link is read); then `resolve_submission()` with `platform_player_resolver(application)` (422 issues under `body`); then `record_submission()` in its own transaction. The 422 for an unknown Event tells a caller only whether an Event code exists, which is not personal data.
- A new match answers 201. A submission that confirmed an existing pending self-reported match answers 200 with that match as stored, its OPEN Code and status included, and a retry of it answers 200 again while the application still has authority for the Event. The application's part is not stored on that match, so it is not one of the application's submissions and the reads answer 404 for it.
- The reads show only matches whose `submitted_by_application` is the token's application, in any status, voided included, and only while the application still acts for the match's Event's Organizer: that Organizer owns it or grants it (`permissions.partner_readable`). Any other code, malformed or unknown, is the same 404. The list filters by `external_id` (at most 100, the bulk limit), `status`, and `held`, and pages newest first.
- Each match shows its `status`, `held` (an open possible duplicate flag holds it and it is not voided, the rule the first-party reads use), and `correction`: the OPEN Code of the Correction that replaced it, when that Correction's submitter is the same application, else null. A Correction an Organizer member makes keeps the application as its submitter (ADR 0013), so it is named too. No response names or links the other Match of a flag (ADR 0011).
- Each match also shows `match_type`, the stored type (added for #561): the application's own label for a direct match (ADR 0128), the Event's kind when the match was recorded for an Event match, and `self_reported` only in the 200 for a self-reported match the submission confirmed. An application needs it to check the label it sent. A new response field is not a breaking change (ADR 0121). The application's own name is not in any partner response: it knows its name, and only players need it (ADR 0053).
- A player is shown by OPEN Code only when `apps.players.sharing.shared_with_partners` allows it: an active Account, a birth year and month, and 18 or older. A platform player ID is shown only for such a player, and only from the confirmed links of the Event's Organizer (ADR 0083). Otherwise both are null. The match still records (ADR 0009). No rating, name, or birth date is shown.
- A 409 for an exact duplicate of another submitter's match carries no `existing_code`; a repeated `external_id` always names the earlier match (decision F2). This answers ADR 0011's and ADR 0015's question for partners.
- The submitting application is stored on the Match. `record_match()` records `match.confirm` with the application as actor when it creates a match confirmed or confirms a pending one, and a new `match.trial_record` Audit Event for each trial match (ADR 0064) it creates, on every submission path, with the submitter as actor, in the same transaction. A trial Correction made by `edit_match()` records `match.edit` as before.
- After an Organizer removes its grant, the application can no longer read the matches it submitted for that Organizer's Events; they come back if the Organizer grants it again. Verification is not part of this rule. `PartnerAuth` still refuses a suspended, revoked, or unapproved application, and a token or Scope Set without the operation's scope. Partner operations are not held for new agreement versions (ADR 0082): that hold is on first-party operations only.

## Consequences

- A partner that reconciles by `external_id` never finds a match it confirmed with a 200. The 200 tells it this happened, and the payload doc says so.
- A null `code` on a player the partner named tells it that OPEN does not share that player. ADR 0009 requires the response to withhold the player; it cannot also hide that it withheld one.
- A 409 for an exact duplicate still tells the partner that a match with those players, date, and scores exists, as it does for every submitter (ADR 0011). The partner already named every player in it.
- A trial match (ADR 0064) that `record_match()` creates is pending with a `match.trial_record` Audit Event, on this path as on every other.
- An Organizer that removes its grant also removes the application's view of the matches it submitted there, platform player IDs included.
- A 409 still names a match the application submitted, whether or not it may read it now: a repeated `external_id` always names the earlier match (decision F2), and `external_id` is unique per application across Organizers. After a grant is removed, a submission for another Organizer's Event with the same `external_id` learns the current code of that match (a Correction's included). No personal data is in it; a later issue may limit the code to matches the application may read.
- The bulk endpoint (#72) follows the same check order per item.

## Decisions on the open questions

The project owner decided these on 2026-12-01 (comment on #32):

1. A submission that confirms a self-reported match keeps the 200, with no later read-back. The 200 body carries the match's OPEN Code and status, so the partner can match it to its own records.
2. Keep the 422 for an unknown Event and the 403 for an Event the application cannot submit for: Event codes are public identifiers, and only approved, rate-limited partners call this. No Event can be private today (`events.Event` has no visibility setting); if one ever can, answer both the same way.
3. Matches submitted during the trial period get an Audit Event (`match.trial_record`).
4. After an Organizer removes its grant, the application can no longer read submissions under that Organizer through OPEN.
5. A null player code for a withheld player is accepted: the partner submitted that player itself.

## Alternatives considered

- **201 for every recorded submission, with a flag in the body.** Rejected: a status code needs no new field in the published format, and a client that ignores the body still sees the difference.
- **An unknown Event answered with the same 403 as a refused one.** Rejected: the published format already names `unknown_event` as a 422, and an Event code is not personal data.
- **Keeping the application's part on a match it confirmed, so the reads list it.** Rejected for now: the Ledger is append-only, so it would need a new row type. A later issue can add it.
