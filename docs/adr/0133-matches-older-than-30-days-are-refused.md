# 0133. Matches played more than 30 days ago are refused

- Status: Proposed
- Date: 2026-12-12
- Amends: [ADR 0052](0052-plausibility-checks-event-dates-and-player-daily-matches.md) (a date inside the Event's dates can still be too old)
- Amends: [ADR 0126](0126-organizer-match-management.md) (the change window is no longer the only limit on old results; the window itself does not change)
- Amends: [ADR 0011](0011-duplicate-match-detection.md) (a resend more than 30 days after the match was played gets `too_old`, not the 409)
- Amends: [ADR 0013](0013-match-confirmation-and-changes.md) (an expired or voided match can be sent again only within 30 days of the date it was played, and a late submission does not confirm a pending match)
- Amends: [ADR 0036](0036-csv-results-files.md) (a row too old by the day of the upload fails with `too_old`, so uploading a file again later does not list it as a duplicate)
- Amends: [ADR 0085](0085-partner-match-submission-and-reads.md) (a retry more than 30 days after the match was played gets `too_old`, not the earlier answer)
- Amends: [ADR 0091](0091-partner-bulk-match-submission.md) (a request sent again lists a match played more than 30 days ago as `too_old`, not as a duplicate)
- Amends: [ADR 0130](0130-organizer-members-change-matches-they-played-in.md) (a voided or expired result can be added again only within 30 days of the date it was played)

This answers issue #594. The project owner decided on 2026-12-12: "no submissions more than 30 days out".

## Context

The Organizer change window (ADR 0126) refuses changes more than 30 days after the Event's end date. A member sets that date, and can change it while no match names the Event. So a member could create a new Event over old dates, or move an empty one, and then record matches from any day in its span. Partner Applications and players' own reports had no limit on old dates at all.

An old result is hard to check. The players may not remember the score, and a late match changes every rating calculated after it.

## Decision

- **The rule.** A new match is refused when it was played more than 30 days before the day OPEN received it, by the UTC date. A match played exactly 30 days before is accepted. It reads the match's date played (`played_on`), never the Event's dates.
- **Everyone.** It applies to every submitter and every path that records a new match: a player's report, a match an Organizer member adds, a CSV row, and a Partner Application's single and bulk matches, with and without an Event. The bulk check gives the same answer.
- **The answer.** One 422 issue on `played_on`, code `too_old`. Its fixed text names the limit and never the date sent. A date that is too old gets no second issue for being outside the Event's dates. The permission check still comes first, so a refused submitter learns nothing new.
- **CSV rows.** A row is judged by the UTC day its file was uploaded, read from the stored Results File, not the day it is processed. So a late or repeated run never refuses a row that was in time.
- **Corrections.** A correction may always keep the stored date, however old. It may change the date only to one that OPEN would have accepted when the match at the start of its correction chain was recorded: that match's `created_at` UTC date less 30 days. For a CSV row, `created_at` is the day the row was processed, up to about 3 days after the upload, so this limit can only be stricter than the one the row itself met. This holds for every correction (an Organizer's, a player's, a partner's, one that settles a dispute, and one after a void dispute). A restored match keeps its date, so it is never refused for its age.
- **Events (added 2026-12-22).** A new Event cannot have an end date more than 30 days ago, by the UTC date, and neither can an Event whose end date is changed: no match could be recorded with it. This stops a mistake early. The rule on the date played is still the one that keeps old matches out. The start date may be any age. An Event that a match names is left out: only the admin can change its dates, and may need old ones so that a correction fits them. The answer is a 422 on `end_date`.
- **In the code.** `MATCH_MAX_AGE_DAYS` and `earliest_played_on()` are in `apps/matches/services.py`, beside the other validation rules. `validate_match()` takes the earliest date as plain input. `draft_match()` requires it from every caller, with no default, so a new path cannot leave the rule out by accident. The day a match is received never comes from a client.

## Consequences

- A new league cannot load a past season, and a long Event's early matches must be sent within 30 days of being played. The owner accepted this.
- An Event whose start date is old, or that ended before today, does not let old matches in.
- An honest mistake in a date can be fixed at any time the correction itself is allowed, to any date that was in time when the first match was recorded. No number of corrections carries a match back past the limit.
- A correction that keeps an old date can still change the teams and scores, as before. The existing rules decide who may make it.
- **Known limit.** When a stored date is older than the limit for a correction (a match recorded before this rule, or a CSV row processed late), a correction that changes it to a newer date by mistake cannot be undone: a later correction cannot move the match back to its old date, because only the date of the match it corrects is always allowed.
- A match that expired more than 30 days after it was played cannot be sent again. ADR 0013 voids an expired match so that the players can submit it again. That now works only when the match expires within 30 days of the date it was played. Expiry counts from when the match was recorded, so with `MATCH_CONFIRMATION_EXPIRY_DAYS` at 30 or more, and for a dispute that expires at the default 30 days (`MATCH_DISPUTE_EXPIRY_DAYS`), it almost never does.
- A match that is voided and sent again is a new match. After 30 days it is refused, so a match can no longer be moved to another Event that way.
- Sending a match again once it is too old answers 422 `too_old`, not the 409 that names the earlier match, because validation runs before the duplicate checks. A partner that retries late reads its matches to see what was recorded. For the same reason, a late submission no longer confirms a pending match.
- Matches recorded before this rule stay. They may be corrected on their stored date.
- For partners this tightens validation, which ADR 0121 counts as a breaking change. No application is approved for production yet, so it needs a changelog entry only.
- Most tests record matches on fixed old dates, so the root `conftest.py` turns the limit off unless a test is marked `match_age_limit`. A test of a path that records matches needs that mark to see the rule.

## Alternatives considered

- **Only a limit on the Event's end date.** Rejected: a long Event would still let old matches in, and a match with no Event would have no limit.
- **A setting.** Rejected: this is a rule of the standard, so an operator should not loosen it.
- **The same 30 days from today for corrections.** Rejected: nobody could fix a score once the match was 30 days old.
- **Any date for corrections.** Rejected: a member could record a match with a recent date and then correct it to an old one.
