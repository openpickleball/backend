# 0085. Partner match submission and reads of its own matches

- Status: Proposed
- Date: 2026-12-01

This answers issue #32. The issue comments left several choices to it: how to tell a partner that its submission confirmed a pending match, the order of the checks, and what a partner's 409 shows (ADR 0011, ADR 0015).

## Context

An approved Partner Application submits matches in the open submission format (#80) and reads them back to see when one stops counting (#72). `resolve_submission()` runs before `record_match()`'s permission check, so on its own it would tell any caller whether a Player, Club, or platform player ID link exists, players aged 13 to 17 included (ADR 0009). `record_match()` may also confirm an existing pending self-reported match instead of creating one (ADR 0013), and that match does not carry the application's `external_id` or Event.

## Decision

- Three operations on `partner_router` (`apps/matches/api.py`), mounted at `/api/v1/partner/`, each with `PartnerAuth` and `partner_throttle`: `POST /partner/matches` (`submit_partner_match`, `matches:write`), `GET /partner/matches/{code}` (`get_partner_match`, `matches:read`), and `GET /partner/matches` (`list_partner_matches`, `matches:read`).
- The submission checks run in this order: the body (422); the Event by its code (an unknown or malformed code is a 422 `unknown_event` on `body.event`, and nothing else is looked up); the application's authority for that Event (`permissions.can_submit_for_event`; a refusal is the 403 `forbidden` with fixed text, before any Player, Club, or platform link is read); then `resolve_submission()` with `platform_player_resolver(application)` (422 issues under `body`); then `record_submission()` in its own transaction. The 422 for an unknown Event tells a caller only whether an Event code exists, which is not personal data.
- A new match answers 201. A submission that confirmed an existing pending self-reported match answers 200 with that match as stored, and a retry of it answers 200 again. The application's part is not stored on that match, so it is not one of the application's submissions and the reads answer 404 for it.
- The reads show only matches whose `submitted_by_application` is the token's application, in any status, voided included. Any other code, malformed or unknown, is the same 404. The list filters by `external_id` (at most 100, the bulk limit), `status`, and `held`, and pages newest first.
- Each match shows its `status`, `held` (an open possible duplicate flag holds it and it is not voided, the rule the first-party reads use), and `correction`: the OPEN Code of the Correction that replaced it, when that Correction's submitter is the same application, else null. A Correction an Organizer member makes keeps the application as its submitter (ADR 0013), so it is named too. No response names or links the other Match of a flag (ADR 0011).
- A player is shown by OPEN Code only when `apps.players.sharing.shared_with_partners` allows it: an active Account, a birth year and month, and 18 or older. A platform player ID is shown only for such a player, and only from the confirmed links of the Event's Organizer (ADR 0083). Otherwise both are null. The match still records (ADR 0009). No rating, name, or birth date is shown.
- A 409 for an exact duplicate of another submitter's match carries no `existing_code`; a repeated `external_id` always names the earlier match (decision F2). This answers ADR 0011's and ADR 0015's question for partners.
- No new Audit Event type. The submitting application is stored on the Match, and `record_match()` already records `match.confirm` with the application as actor when it creates a match confirmed or confirms a pending one.
- An application keeps reading its own submissions after its Organizer removes its grant or is unverified. `PartnerAuth` still refuses a suspended, revoked, or unapproved application, and a token or Scope Set without the operation's scope.

## Consequences

- A partner that reconciles by `external_id` never finds a match it confirmed with a 200. The 200 tells it this happened, and the payload doc says so.
- A null `code` on a player the partner named tells it that OPEN does not share that player. ADR 0009 requires the response to withhold the player; it cannot also hide that it withheld one.
- A 409 for an exact duplicate still tells the partner that a match with those players, date, and scores exists, as it does for every submitter (ADR 0011). The partner already named every player in it.
- A trial match (ADR 0064) is created pending with no Audit Event, on this path as on every other.
- The bulk endpoint (#72) follows the same check order per item.

## Alternatives considered

- **201 for every recorded submission, with a flag in the body.** Rejected: a status code needs no new field in the published format, and a client that ignores the body still sees the difference.
- **An unknown Event answered with the same 403 as a refused one.** Rejected: the published format already names `unknown_event` as a 422, and an Event code is not personal data.
- **Keeping the application's part on a match it confirmed, so the reads list it.** Rejected for now: the Ledger is append-only, so it would need a new row type. A later issue can add it.
