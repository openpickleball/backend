# 0130. Organizer members change matches they played in

- Status: Proposed
- Date: 2026-12-11
- Amends: [ADR 0126](0126-organizer-match-management.md) (its "Who" bar, and the #585 amendment's rule that the single-match operations refuse a member's own result)

This answers issue #596. The project owner's decision is on issue #585: "Organizers are vetted. They should be able to upload their own matches. The risk for fraud is low."

## Context

ADR 0126 (#566) set one bar for the Organizer's match operations: the same as settling a dispute, so a member whose Player is in the match's correction chain, or among the new players, was refused. `create_event_match` answered such a member 403 `forbidden`, and `correct_event_match` and `void_event_match` the unknown-code 404.

The #585 amendment let the CSV upload record rows with the uploader's own Player, since Organizers are vetted, but kept the refusal on the single-match operations. A member who plays in their own league could then upload their match in a CSV file but not add it, fix its score, or void it one match at a time.

Changing a disputed match is different. A correction or a void of a disputed match settles the dispute, and ADR 0034 keeps that away from anyone who plays in it: no one settles a dispute on their own result (`settles_dispute`).

## Decision

- **Own matches.** A member of the Event's verified Organizer may add, correct, and void a pending or confirmed match they play in, or one whose correction chain they are in, and may add their own Player in a correction. The answers, the status, the audit events, the notices, and the flags are the same as for a member who does not play.
- **Not a disputed match.** A disputed match stays with another member when the member plays in any match of its correction chain, or when their correction would add them to it. `organizer_change_refusal` returns `denied` for these, so the API answers with the unknown-code 404, as before. The rule reads the match's status from the database in the same query as its Event and trial, and `edit_match` and `void_match` check it again under the match's row lock, so a dispute that commits between the first check and the lock refuses the change with nothing written.
- **The rest is unchanged.** The trial (409 `organizer_trial`), the 30-day window (409 `change_window_closed`), the step-up, the non-member 404, and the dispute operations (`resolve_match_dispute`, `correct_disputed_match`) apply as before. The own-player helper `own_player_ids` is removed.

## Consequences

- A member who plays in a pending or confirmed match now gets the trial or window 409 where they got a 404 (or a 403 on the add). Members already learn the Event's dates, so nothing leaks.
- A member can record, correct, or void a result that moves their own rating with no other confirmation (hard rule 8). The owner accepted this risk. What limits it: every player gets the recorded or void notice and can dispute an added match or a correction; a dispute on the member's match is settled only by another member, or ends by withdrawal or expiry; moderators can bulk void a submitter's matches (`void_submitter_matches`); and the unusual submission flags still apply.
- An Organizer with one member cannot settle a dispute on a match that member plays in. It ends by withdrawal or by expiry (`MATCH_DISPUTE_EXPIRY_DAYS`), as before.
- `create_event_match` no longer answers 403 `forbidden`. No error code is added or removed.

## Alternatives considered

- **Drop the own-player rule entirely.** Rejected: `correct_event_match` and `void_event_match` would then let a member settle a dispute on their own match, which ADR 0034 refuses.
- **Keep the rule.** Rejected by the owner on #585 and #596.
