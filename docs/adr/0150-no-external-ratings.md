# 0150. OPEN takes no external ratings

- Status: Proposed
- Date: 2026-12-20
- Amends: [ADR 0009](0009-personal-data.md) (OPEN will not store an External ID or an external rating for a player, so neither is an identifying field or part of Account deletion)
- Amends: [ADR 0025](0025-rating-state-history-and-replay-provenance.md) (`imported_reliability` is no longer stored)
- Amends: [ADR 0031](0031-rating-lookup-and-history.md), [ADR 0074](0074-player-rankings.md), [ADR 0086](0086-partner-rating-reads.md), and [ADR 0146](0146-match-prediction.md) (no rating carries `imported_reliability`)
- Amends: [ADR 0034](0034-lowest-level-resolution.md) (there are no seeds for Organizers to check, and no seed or External ID flags)
- Amends: [ADR 0051](0051-player-data-export.md) (`imported_reliability` leaves each rating and rating history item, so `format_version` is `"6"`)
- Amends: [ADR 0110](0110-reliability-levels.md) (there is no imported reliability to keep apart from the level)
- Amends: [ADR 0135](0135-webhook-events-outbox.md) (`rating.updated` loses `imported_reliability`, so the payload version is 2)

This answers issue #746.

## Context

The plan let a new player start from a rating they had in a standard external rating system, first typed by the player (decisions Q14 and F14 in #1), later perhaps verified. Hard rule 5 allowed an external rating as a seed only.

None of it was built. The one trace was `imported_reliability`, the engine's field for the reliability that comes with such a rating. The backend stored it and sent it with every rating, and it was always null.

On 2026-12-20 the project owner dropped self-reported external player IDs, self-reported external ratings, and verified external ratings. The engine's own documentation already recorded that its evaluation's seeding test did not pass its rule, so the first release was not going to seed players from external ratings.

## Decision

- **No external rating, of any kind.** OPEN takes no rating or reliability from another rating system, whether a player types it or someone verifies it. OPEN does not ask a player for their ID in one. Every player starts at the engine's default, and a rating changes only through OPEN matches. Hard rule 5 now says so.
- **`imported_reliability` goes** from the rating tables, the API, the partner API, the `rating.updated` webhook event, and the data export.
- **The engine keeps its seeding functions.** The engine is a separate package. The backend never calls `seed_external_rating()`, and its adapter leaves the engine's field out.

These are different things and stay: a match's `external_id`, which is the sending application's own ID for the match; platform player IDs, which link a player on a partner's platform to their OPEN Code (ADR 0083, ADR 0115); and self-reported matches.

## Consequences

- Removing the field breaks the partner contract. ADR 0121 allows that with a changelog entry until the first Partner Application is approved for production.
- A webhook event stored before the deploy keeps its version 1 body. Later events have version 2.
- The rating lookup's cached answer changes shape, so `KEY_VERSION` is 4.
- ADR 0149 planned `format_version` `"6"` for its own change. Whichever is built second takes the next number.
- The player app must stop reading the field before this is deployed (openpickleball/frontend#820).
- The migration drops columns that the old code reads. The deploy runs `migrate` in its pre-deploy job, so rating reads and live updates of the old release fail until it is replaced. This is accepted while OPEN has no real players, as in ADR 0070.
- A new player's first ratings rest only on their OPEN matches, so a strong or weak newcomer takes some matches to reach their level.

## Note for issue #862 (2026-12-26): an estimated rating at signup

Signup asks one optional question: what the player thinks their rating is, from 2.00 to 8.00. The answer is the player's own estimate, not a rating from another system, so this decision allows it.

- **Why OPEN asks.** The meaning of a rating gap is a declared choice, and OPEN ratings can't check it by themselves. The evaluation can later compare the gap between players' own estimates with the real scores (openpickleball/engine#249, by the rule set in advance in openpickleball/evaluation#47).
- **Never a seed.** Every player still starts at the engine's default. Nothing that rates, ranks, or replays reads the answer, so ratings, reliability, rankings, and replays are the same with it and without it. Using it as a start would need a new decision.
- **What is stored.** `estimated_rating` with two decimals, or nothing, and `estimated_rating_given_at`, when the player gave it, on the Player: the time of signup for an estimate given there. Until the Player exists, the signup hold keeps the estimate, and the row's `created_at` is its time (ADR 0094). A Player made from the create body gets the time of the create.
- **What is accepted.** A plain number with at most two decimals. A value out of range, with more decimals, or that is not a number is refused with fixed text, not rounded to fit. Text is read exactly. A JSON number is read as the nearest float before OPEN checks it, so a client that wants the value read as typed sends text. No message or API description shows an example value, because an example could sway the answer.
- **Given once, and removable.** Only signup and the Player create take it. The player cannot change it later, because an answer given after the first matches would no longer be a guess. The maintainer decided on 2026-12-27 that the player may remove it: `PATCH /api/v1/me/player` takes null for it and refuses every other value. Removing it clears its time too and records one `player.profile_change` Audit Event with the field name only. A removed estimate cannot be given again. Account deletion and the under-13 removal also clear it.
- **Who sees it.** The player: in their own profile, in their signup details while those wait, and in their data export. No other player, partner, or admin page shows it, and no Audit Event or log holds it. Since 2026-12-31 the maintainer has it too, in the private files of the evaluation (the last point). Players of every age are asked.
- **Not encrypted.** It identifies nobody (ADR 0009), and it is the same kind of data as a stored rating, which is plain. A plain column lets the database check the range.
- **The evaluation export holds it, for scoring only** (ADR 0157, decided by the project owner on 2026-12-31). `estimates.csv` has the OPEN Code and the estimate of each player in that export's matches who gave one and has not removed it, as METHOD.md of `openpickleball/evaluation` defines it. A removal or an Account deletion does not reach a file made before it. A scoring export runs only when Privacy Policy version 32 or later is accepted.
