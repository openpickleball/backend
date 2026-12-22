# 0154. An organizer voids a whole results upload

- Status: Proposed
- Date: 2026-12-22
- Amends: [ADR 0125](0125-bulk-void-in-the-background.md) (a stored bulk void run can also be an organizer's, with its own actor rule and notices)
- Amends: [ADR 0032](0032-submission-batches-and-bulk-void.md) (the Event's organizer voids a batch too, when it is a Results File's)
- Amends: [ADR 0036](0036-csv-results-files.md) (the organizer's void also fails a pending file as `voided`)
- Amends: [ADR 0126](0126-organizer-match-management.md) (a member may void every match of one Results File in one action, and may void a match still waiting for confirmation during the trial, this way only)
- Amends: [ADR 0131](0131-players-dispute-an-organizers-void.md) (a void from the void of a whole file can be disputed too)

This answers issue #761. The project owner's decisions are on the issue (2026-12-21).

## Context

An organizer who uploaded the wrong CSV file had to void its matches one at a time. A file can hold 1000 rows. Uploading a corrected file does not undo the first one: a row with a changed date or player is another match, and both count. A moderator could already void a whole upload (ADR 0032, ADR 0125), but the organizer who made the mistake could not.

This is a security-sensitive area. One action changes the ratings of many players, and the actor is not a moderator.

## Decision

- **Who.** Any member who may void the Event's matches one at a time, not only the uploader. The request needs a recent two-factor step and a reason, and is refused after the change window. Reading the file's report stays with the uploader.
- **One file, by its batch.** The run finds matches only by the file's Submission Batch. It never reaches another match, a correction included.
- **The file stops first.** A file still being processed fails as `voided` before the run is stored, so it records no row afterward.
- **The same background run.** The request stores a `BulkVoidRun` with the scope `organizer`, and the task of ADR 0125 runs it: in parts, resumable, one match per transaction, with exact counts and one `match.bulk_void` Audit Event at the end. It shares the batch's lock with a moderator's run. A file has at most one unfinished organizer run: a second request gets 409 `conflict`.
- **The rule is asked for each match.** The run asks no moderator rule. Each match goes through `void_match` as the organizer's single void does, with every check again under the match's locks. A member who loses their authority partway has the rest refused. A refused match never stops the run.
- **The trial exception.** While the Organizer is in its trial, and for a match recorded in it, only a match still waiting for confirmation is voided. A confirmed or disputed one is refused. A trial cannot end while a match is disputed, so an organizer must not clear disputes this way. The single void still refuses every match in the trial.
- **The same record as a single void.** A match that is not disputed gets `match.void` with the rule `organizer_void`, so its players can dispute the void (ADR 0131). A disputed one gets `dispute.outcome`, because voiding it settles the dispute. That keeps the settled dispute final for a member who plays in the match (ADR 0130).
- **Corrected matches keep counting.** The run does not follow a correction. The result lists the OPEN Code of each version that still stands, read when it is asked for, so the organizer can void it by hand.
- **One notice.** The run stores the matches it voided and sends each player one void notice when it finishes, not one per match: one email and one push. The in-app list still shows one entry per match, as for an upload's recorded matches.
- **Reading the result.** Any member who may manage the Event's matches reads the newest run's state and counts. The answer never says who asked for it, or why, and never shows a moderator's run.

## Consequences

- An organizer undoes a wrong file in one action and then uploads the right one. Until the run finishes, rows of the new file can still be duplicates of the old one, so the organizer waits for it.
- Players learn of the void when the run finishes, not match by match. If the notice task cannot be queued, the notices are lost, as for an upload (ADR 0041). The matches still show as voided, and the players can still dispute.
- Voiding a waiting match during the trial also ends an open possible duplicate flag on it, which is one of the things that keeps a trial open. That is accepted: such a match never counted, and the trial still needs its number of confirmed matches. A member who plays in the other match of that flag can end its hold this way, which the moderator's bulk void refuses (ADR 0032).
- A player can dispute the void of a trial match, but nobody can settle that dispute (ADR 0131). It ends by withdrawal or expiry, and the void stands. No notice promises a review of it, and the notice about one voided match and the void dispute notice say that the organizer cannot bring the match back right now. The moderators still see the dispute when they review the Organizer (ADR 0037).
- A match played more than 30 days ago can be voided but not uploaded again (ADR 0133). The operation says so, and names the correction as the way to fix such a match. A trial Organizer has no such way.
- The window is checked for each match when it is voided. A run that starts on the last day and goes on past midnight UTC has its remaining matches refused.

## Alternatives considered

- **Give the organizer the moderator's run.** Rejected: its rules are for moderators, it tells no player, and its voids cannot be disputed.
- **Follow corrections and void them too.** Rejected by the owner: a correction is a deliberate later statement about the result.
- **Refuse the whole request when one match cannot be voided.** Rejected: one disputed match would leave 999 wrong ones counting.
- **Let the single void accept a waiting trial match too.** Not part of this decision. The issue asks for the upload only.
