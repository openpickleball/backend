# 0130. Organizer members change matches they played in

- Status: Proposed
- Date: 2026-12-11
- Amends: [ADR 0126](0126-organizer-match-management.md) (its "Who" bar, its "Reasons" rule, and the #585 amendment's rule that the single-match operations refuse a member's own result). "Reasons" let only an actor that meets the dispute-settling bar store free text; now a member who plays in the match also stores the required reason when they correct or void it outside a dispute.
- Amends: [ADR 0013](0013-match-confirmation-and-changes.md) (an exact duplicate from a member who plays in the pending match no longer confirms it when a dispute on its correction chain was settled or corrected away)
- Amended by: [ADR 0131](0131-players-dispute-an-organizers-void.md) (issue #586: a settled dispute of a void also counts as settled, and a void can be disputed)
- Amended by: [ADR 0133](0133-matches-older-than-30-days-are-refused.md) (issue #594: a voided or expired result can be added again only within 30 days of the date it was played)

This answers issue #596. The project owner's decision is on issue #585: "Organizers are vetted. They should be able to upload their own matches. The risk for fraud is low."

## Context

ADR 0126 (#566) set one bar for the Organizer's match operations: the same as settling a dispute, so a member whose Player is in the match's correction chain, or among the new players, was refused. `create_event_match` answered such a member 403 `forbidden`, and `correct_event_match` and `void_event_match` the unknown-code 404.

The #585 amendment let the CSV upload record rows with the uploader's own Player, since Organizers are vetted, but kept the refusal on the single-match operations. A member who plays in their own league could then upload their match in a CSV file but not add it, fix its score, or void it one match at a time.

Changing a disputed match is different. A correction or a void of a disputed match settles the dispute, and ADR 0034 keeps that away from anyone who plays in it: no one settles a dispute on their own result (`settles_dispute`). Changing the match after another member settled its dispute would overturn that decision, so it is the same conflict.

## Decision

- **Own matches.** A member of the Event's verified Organizer may add, correct, and void a pending or confirmed match they play in, or one whose correction chain they are in, when no dispute on that chain was settled, and may add their own Player in a correction. The answers, the status, the audit events, the notices, and the flags are the same as for a member who does not play.
- **Not a match with a dispute, open or settled.** Such a match stays with another member when the member plays in any match of its correction chain, or when their correction would add them to it. `organizer_change_refusal` returns `denied` for these, so the API answers with the unknown-code 404. The rule reads the match's status from the database in the same query as its Event and trial, and `edit_match` and `void_match` check it again under the match's row lock, so a dispute that commits between the first check and the lock refuses the change with nothing written.
- **What "settled" means.** A `dispute.outcome` Audit Event, or a `match.edit` Audit Event whose `before` status is disputed, on any match of the correction chain. The match's status keeps no trace of a dispute that ended. The audit log does, it is append-only, and each event is written in the transaction that ended the dispute. A dispute its players withdrew writes neither, so it does not count. The log is read only for a member who plays.
- **No confirming a disputed result alone.** Adding the exact result of a pending match confirms that match (ADR 0013). When the member plays in its correction chain and a dispute on that chain was settled, or a player's own correction ended it, the add is a 409 `duplicate_match` instead. A player on each team, or another member, confirms it.
- **The rest is unchanged.** The trial (409 `organizer_trial`), the 30-day window (409 `change_window_closed`), the step-up, the non-member 404, and the dispute operations (`resolve_match_dispute`, `correct_disputed_match`) apply as before. The own-player helper `own_player_ids` is removed.

## Consequences

- A member who plays in a pending or confirmed match now gets the trial or window 409 where they got a 404 on the correction and the void. A match with a dispute in its correction chain, open or settled, is still a 404, whatever the trial or the window. Members already learn the Event's dates, so nothing leaks.
- A member can record, correct, or void a result that moves their own rating with no other confirmation (hard rule 8). The owner accepted this risk. What limits it: every player gets the recorded or void notice and can dispute an added match or a correction; a dispute on the member's match is settled only by another member, who alone may change it afterwards, or ends by withdrawal or expiry; moderators can bulk void a submitter's matches (`void_submitter_matches`); and the unusual submission flags still apply.
- An Organizer with one member cannot settle a dispute on a match that member plays in. It ends by withdrawal or by expiry (`MATCH_DISPUTE_EXPIRY_DAYS`), as before.
- A void has no dispute, because a voided match never changes. A player who disagrees with a member's void of their shared match can only contact the Organizer or OPEN.
- A member may void one side of a possible duplicate hold when they play in both matches. That releases the other match, which then counts, with no vouch from anyone else.
- A member may confirm their own pending self-report, when no dispute on it was settled, by adding the same result to an Event. The other team does not confirm it first.
- A member can also do the voiding alone. They correct their own disputed self-report to another date, which voids it, then add the first result again to an Event. It is a new match with no link to the disputed one and no near copy on its date, so it counts at once with no hold. The players are notified and can dispute it.
- A member may add a near copy (the same teams and date, other scores) of a match whose dispute is open, or even settled, and may add the same result again once the match was voided or expired. The CSV upload already allows both. A near copy of a match that is not voided gets a possible duplicate flag, so neither counts until the hold ends. The players are notified and can dispute the new match.
- `void_submitter_matches` finds matches by their submitter. It does not find a member's corrections of matches someone else submitted, nor a pending match the member confirmed by adding the same result, since the member did not submit them.
- `create_event_match` no longer answers 403 `forbidden`. No error code is added or removed.

## Alternatives considered

- **Refuse only while the dispute is open.** Rejected in review: a member could wait until another member settled the dispute, then void or correct the match and overturn it.
- **Drop the own-player rule entirely.** Rejected: `correct_event_match` and `void_event_match` would then let a member settle a dispute on their own match, which ADR 0034 refuses.
- **Keep the rule.** Rejected by the owner on #585 and #596.
