# 0131. Players dispute an organizer's void

- Status: Proposed
- Date: 2026-12-12
- Amends: [ADR 0013](0013-match-confirmation-and-changes.md) (a voided match can now be corrected by a new match, only to settle a dispute of its void)
- Amends: [ADR 0034](0034-lowest-level-resolution.md) (the Organizer also settles a dispute of its own void, and an unsettled one leaves the void standing)
- Amends: [ADR 0126](0126-organizer-match-management.md) (a void by the Organizer's operation can be disputed)
- Amends: [ADR 0130](0130-organizer-members-change-matches-they-played-in.md) (a settled void dispute counts as a settled dispute, and a void does have a dispute)
- Amends: [ADR 0037](0037-organizer-reports.md) (the moderators' review of an Organizer also counts void disputes)
- Amends: [ADR 0051](0051-player-data-export.md) (a `void_disputes` section lists the player's own disputes of voids, and each match carries `void_dispute`)
- Amended by: [ADR 0154](0154-organizers-void-a-results-upload.md) (issue #761: the void of a whole results file makes voids that players may dispute too; a trial match can now be voided this way, and nobody settles a dispute of that void)

This answers issue #586. The project owner's decisions are on the issue.

## Context

A member of a verified Organizer can void a match of its Event on their own (ADR 0126), also one they played in (ADR 0130). The players are told, but they could do nothing in OPEN about a wrong void except report the Organizer. Every existing path refuses a voided match with a 409, because the ledger never changes one.

## Decision

- **Beside the match.** The match stays voided for the whole dispute. Each dispute is a `matches.VoidDispute` row: one per player and match, with a time and, once it closes, an outcome. A case is open while any of its rows is open. The row is not part of the ledger, like a `MatchFlag`.
- **Which voids.** Only a void made through the Organizer's operation (`void_match` with `as_organizer=True`) on a match that was not disputed. Its `match.void` Audit Event stores `rule: "organizer_void"`, and the rule reads that. A void that settled an ordinary dispute, an expiry, a moderator's bulk void, a partner application's void, and a match voided by a correction do not qualify. Neither does a void from before this change, whose event has no rule.
- **Who and when.** Any participant, until 30 days after the void, by UTC date (`VOID_DISPUTE_WINDOW_DAYS`). It takes no reason, as disputing a match takes none. A player disputes a void once and may withdraw. Several players may dispute it: they join one case.
- **Who settles.** A member who meets the bar for settling an ordinary dispute (`settles_dispute`): a member with two-factor authentication and no New Member Hold, of the Event's verified Organizer, out of its trial, for a match that is not a trial match, whose Player is not in the correction chain or the new lineup. The member who voided the match may settle it. The 30-day change window of the Event does not apply. An application never settles one.
- **Three outcomes,** each with a required reason. *Upheld*: the void stands. *Restored*: a new confirmed match with the same content. *Corrected*: a new confirmed match with the content the member gives. One outcome closes every open dispute, and the case is then final for every player.
- **A new match, never an un-void.** The new match's `corrects` points to the voided one. The settling member is its submitter. It keeps the Event, Club, and match type, and with the same teams the rating format. It has no Submission Batch, and no external id, since only an application's match has one. The old confirmations are not copied. It goes through today's validation: when that refuses the copy (the Event's dates may have moved), the answer is a 422 that names the recorded match's fields under `match`, nothing is written, and the member corrects the match or upholds the void. Restoring and correcting also need the consent of every Club the match names to the Organizer; without it the member gets the unknown-code 404 as well, and the dispute stays open and in their list. Upholding does not need it. `edit_match` still refuses a voided match.
- **Confirmed at once.** That holds also when the voided match was pending. Whoever may settle the dispute could have confirmed that match alone (`can_confirm_as_organizer` is part of the bar).
- **Unsettled.** The daily expiry closes a case whose oldest open dispute is older than `MATCH_DISPUTE_EXPIRY_DAYS`, and the void stands.
- **The same result recorded again.** An exact copy that is not voided refuses the restore with 409 `duplicate_match`, and the dispute stays open. One result never counts twice. With a near copy the restore succeeds and the possible duplicate flag holds both, as for any new match. The restored match keeps the voided one's place in that order.
- **No way around a settled dispute.** A `match.void_dispute_outcome` event on the correction chain counts as a settled dispute for ADR 0130, so a member who plays in the match cannot void or correct the new one, or confirm it again by adding the same result. A withdrawn or expired case does not count.
- **Notices.** The void notice offers the dispute until its last day when the player can make it. Opening a case sends one `match_void_disputed` notice to the members who may settle it and to the players who have not disputed. Upholding sends the void notice again to the players whose dispute was open. A new match sends the recorded match notice.
- **The API.** New operations on new paths, so every existing operation keeps its 409 for a voided match. `MatchOut` gains a nullable `void_dispute`. It never says which players disputed.

## Consequences

- A void dispute changes no rating until the Organizer brings the match back. A new match asks for the same rating work as any correction, and the ratings then equal a full replay.
- An Organizer whose every member played in the match cannot settle the dispute. It ends by withdrawal or expiry, and the void stands. The player can still report the Organizer. The moderators' review of the Organizer counts void disputes and how they ended.
- A member who is not a player may void the new match again, and the players may dispute that void. It ends: the void operation closes 30 days after the Event, and each player disputes each void once.
- `void_submitter_matches` finds the new match under the settling member, not the original submitter, and the original batch no longer holds it. Corrections already work this way (ADR 0013).
- A moderator's bulk void of a submitter or a batch skips a match an Organizer voided before it, since that match is already voided. A player can still dispute that void afterwards, and a member can restore the match: it then counts again under the settling member, outside the bulk void. A moderator who wants it gone voids the settling member's matches too.
- A partner application whose match was voided and restored does not see the new match, since it did not submit it. Its own match stays voided, with its external id used.
- An open dispute of a player who deletes their Account stays and ends by settlement or expiry. The rows hold no text.
- A member who plays in a match whose void dispute was settled can no longer change the new match, also when they never disputed it.

## Alternatives considered

- **A new match status.** Rejected: the voided match would change again, which hard rule 3 forbids, and every client would meet a new value.
- **`MatchConfirmation` rows for the dispute.** Rejected: those rows are one dispute per player and match, so a player who once disputed the match and withdrew could not dispute its void.
- **Moderators settle it.** Rejected: ADR 0034 settles matters at the lowest level, and OPEN has few moderators.
- **Restore the match when nobody answers.** Rejected by the owner: a contested result never moves ratings by default.
- **A near or exact copy closes the dispute by itself.** Rejected: the copy may be wrong too, and the players would not learn why their dispute ended.
