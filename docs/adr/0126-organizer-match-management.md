# 0126. Organizers list, add, correct, and void their Event's matches

- Status: Proposed
- Date: 2026-12-10
- Amends: [ADR 0034](0034-lowest-level-resolution.md) (who may store a free-text reason)
- Amended by: [ADR 0127](0127-notice-digest-and-daily-email-budget.md) (the void notice waits for the hourly digest)
- Amended by: issue #585, 2026-12-11 (the CSV upload applies the change window, but neither the trial rule nor the own-player rule; see "Amendment: CSV uploads")
- Amended by: [ADR 0130](0130-organizer-members-change-matches-they-played-in.md) (issue #596: a member may add, correct, and void a match they played in, except one with a dispute, open or settled; so a member who plays also stores a reason)
- Amended by: [ADR 0131](0131-players-dispute-an-organizers-void.md) (issue #586: players may dispute a void made by the Organizer's operation for 30 days, and the void notice says so)
- Amended by: [ADR 0133](0133-matches-older-than-30-days-are-refused.md) (issue #594: a new match played more than 30 days ago is refused on every path, so changing an Event's dates no longer lets old matches in; the window itself does not change)
- Amended by: [ADR 0154](0154-organizers-void-a-results-upload.md) (issue #761: a member may void every match of a results file at once, also a pending trial match, and the players then get one void notice for the whole file)
- Amended by: [ADR 0155](0155-previewing-a-results-file.md) (issue #760: the preview of a results file applies the change window as the upload does)

This answers issue #566. The project owner's decisions are in the issue comments of 2026-12-10.

## Context

An Organizer member who uploads results for an Event could not manage those matches afterwards. There was no way to list an Event's matches, fix a wrong score, or remove a match, except by settling a dispute (`/dispute-correction`, `/resolve-dispute`). The frontend's Event page (frontend#573) needs list, correct, void, and add.

## Decision

- **Who.** The same bar as settling a dispute: a member (either role) of the Event's verified Organizer, with two-factor authentication and no New Member Hold, once the Organizer's trial has ended, for a match not recorded during the trial, and whose Player is in no match of the match's correction chain and not among the new players. A Partner Application never acts through these operations. The rule is `apps.matches.permissions.organizer_change_refusal`, which also says why it refuses (`denied`, `trial`, `window_closed`).
- **Window.** A match can be added, corrected, or voided until 30 days after the Event's end date (`ORGANIZER_CHANGE_WINDOW_DAYS`), by the UTC date. After that, changes go through disputes.
- **At once, with notice.** A correction or void takes effect at once, with no player confirmation. Every player in the match whose Account is active is told through the existing channels: a confirmed correction or an added match gets the recorded match notice, as a new organizer submission does, and a void gets a new void notice (email and in-app notification `match_voided`, with push). A player a correction leaves out gets the void notice too, since their match no longer counts; so does a player left out of a member's correction that settles a dispute, and every player of a match a member voids to settle a dispute. A partner application's correction or void sends no void notice, as before. A player can dispute a correction or an added match like any confirmed match.
- **The ledger.** A correction voids the old match and records a new one that references it (`edit_match`). A void voids the match (`void_match`, or `resolve_dispute` for a disputed match). Nothing is edited in place or deleted (hard rule 3).
- **Reasons.** A correction and a void need a reason, kept in the match's audit log. This widens ADR 0034's rule: free text is stored from an actor that meets the dispute-settling bar, now also outside a dispute. Adding a match takes no reason.
- **Enforced in the services.** `edit_match`, `void_match`, and `resolve_dispute` take `as_organizer=True` and check the rule first and again under their usual locks, after the Organizer's share lock, so an unverify, a membership change, or a new trial that commits meanwhile refuses the change. The API checks it first to answer with a stable code.
- **A recent two-factor step.** Adding, correcting, and voiding need a recent two-factor step, as the CSV upload does (`require_step_up`, ADR 0057), checked before any lookup: an older step gets 403 `reauthentication_required`. Listing does not.
- **Listing.** Any member who may manage the Organizer's Events (`can_manage_events`, so also during the trial) lists the Event's matches in any status, each with the Results File it came from.

## Consequences

- An Organizer can fix its own results without waiting for a player to dispute them, and players still learn of every change and can dispute a correction.
- A voided match cannot be disputed: the ledger never reopens a voided match. The void notice tells the player to contact the organizer or report it to OPEN. The owner has decided that a player may dispute an organizer's void (issue #566), with a restore recorded as a new match that references the void. How a disputed void is held, settled, and expired is not decided yet, so it is not built here.
- Two new 409 codes, `organizer_trial` and `change_window_closed`. Neither reaches a partner.

## Amendment: CSV uploads (issue #585)

A CSV results upload (#71, ADR 0036) let a member add matches for an Event that ended long ago, which these operations refuse.

### Decision

- **The window.** An upload is refused with 409 `change_window_closed` and the same message, and nothing is stored, when the UTC date is more than 30 days after the Event's stored end date. It is checked after the member check, under the Event row's share lock, so anyone else still gets the unknown-code 404 and learns nothing about the dates. The end date is the one a member set, and a member can change it while no match names the Event, so the window is firm only for an Event that already has matches, as for the other organizer changes. It is checked at upload only, never per row: a file uploaded on the last day can still record rows after the window closes, for a little over 3 days (`PENDING_EXPIRY`, until the sweep expires it) when its processing is retried.
- **Not the own-player rule.** A row with the uploader's own player on either team is recorded like any other row. Organizers are vetted, so the fraud risk is low (the user's decision on #585, 2026-12-11). The single-match operations (`create_event_match`, `correct_event_match`, `void_event_match`) still refuse a member's own result.
- **Not the trial.** The trial rule does not apply to uploads: an upload during the Organizer's trial still records trial matches (ADR 0064). The window applies during the trial too.
- **One rule.** The window rule is `window_closed_after` in `apps.matches.permissions`: `organizer_change_refusal` applies it to the end date it reads with the trial in one query, and the upload calls `change_window_closed`, which reads the Event's end date by id and applies the same rule. The own-player rule, `own_player_ids`, stays with `organizer_change_refusal` only.
