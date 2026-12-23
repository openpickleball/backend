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
- ADR 0149 planned `format_version` `"6"` for its own change. It was built second, before any release had `"6"`, so both changes share that number.
- The player app must stop reading the field before this is deployed (openpickleball/frontend#820).
- The migration drops columns that the old code reads. The deploy runs `migrate` in its pre-deploy job, so rating reads and live updates of the old release fail until it is replaced. This is accepted while OPEN has no real players, as in ADR 0070.
- A new player's first ratings rest only on their OPEN matches, so a strong or weak newcomer takes some matches to reach their level.
