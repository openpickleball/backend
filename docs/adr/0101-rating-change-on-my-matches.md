# 0101. The rating change on each of a player's own matches

- Status: Proposed
- Date: 2026-12-05
- Amended by: [ADR 0103](0103-singles-and-doubles-are-the-only-official-ratings.md) (#499: overall `doubles` is one of the two official OPEN ratings, which is why each doubles match shows its change there)
- Amended by: [ADR 0106](0106-rating-change-on-a-single-match.md) (#500: the single-match read `get_match` also returns `MyMatchOut`, with the viewer's own change under the same rules)
- Amended by: [ADR 0156](0156-rating-change-on-a-players-match-list.md) (#787: a player's match list also carries `rating_change`, the listed player's change, shown to every signed-in Account)
- Amended by: [ADR 0166](0166-explain-a-rating-change-from-the-newest-calculation.md) (#702: the change now comes from the match's current engine update, not from the rating history, so a replay can move it and a match only a replay rated has one)
- Amended by: [ADR 0170](0170-shown-ratings-never-below-2.md) (#863: a change on a rating from parameter set `v2` on is the difference of two shown ratings, not the engine's `delta`)

This answers issue #465. It builds on [ADR 0073](0073-player-stats-and-the-match-behind-each-rating-change.md) (the match behind each rating change) and [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md), and changes neither.

## Context

The app's Home page lists a player's recent matches and should show how much each one moved their rating, for example "Won, +0.04". The app may not work the number out itself: ratings and their changes come from the backend. The backend may not either: it never computes a rating or a change (hard rule 2). The only per-match change OPEN stores is the engine's `delta` on a live update row of the rating history, which ADR 0073 already shows the player with that match's code. A replay row names no match, so a match rated only by a replay has no per-match change anywhere.

## Decision

- **Only the player's own list.** Each item of `GET /api/v1/me/matches` (`list_my_matches`) is a `MyMatchOut`: the `MatchOut` every match response shows, plus `rating_change`. No other match response carries it, and no other player's feed shows it. The list holds only matches the viewer played in, so the change is always their own, which their own rating history already shows them (ADR 0073, ADR 0097).
- **Read from the rating history, never computed.** `rating_change` is the viewer's own `live_update` history row for that match: its stored `delta` and its `provisional` label, with `demonstration: true`, as the rating history item for that match shows them. Since ADR 0166 it is the player's delta in the match's current engine update instead.
- **Singles, or doubles overall (the owner's decision on PR #495, 2026-12-05).** A singles match shows the `singles` row. Every doubles match, plain, mixed, men's, or women's, shows the overall `doubles` row, never its category row. When overall `doubles` has no live update row naming the match, `rating_change` is null, even if the category has one. Since ADR 0166 the same holds for the match's engine update: only the one in `singles` or overall `doubles` is read. The rating format is not returned, as for every `MatchOut` (ADR 0024).
- **Null when the match did not change the rating.** `rating_change` is null when the match does not count now (`Match.objects.counted()`: pending, disputed, voided, or held), even when a live update rated it before it stopped counting, and when no live update row of the viewer names it in that format: not applied yet, rated only by a replay, or a live update row with no stored delta. Since ADR 0166 it is null when the match does not count now or has no stored engine update in that format, and a match only a replay rated has a change.
- **Replays are a known limit, accepted for now (the owner, PR #495).** A replay row names no match, so a match only a replay rated has no per-match change to show. A later change may record the match behind each replay change so `rating_change` can show it. ADR 0166 is that change, for the player's own matches.
- **One query per page.** `apps.ratings.match_changes.viewer_rating_changes` reads the changes of a whole page in one query, so the list's query count stays fixed.

## Consequences

- The change shown is the number the live update stored. A later replay can move the rating differently; the history keeps the live update's delta, and so does this field, so the two never disagree. Since ADR 0166 this field follows the replay, so the two can differ.
- A match rated only by a replay (a late match, a correction of a live-rated match, a match a live update could not continue) shows null for good. The app shows no change for it. Since ADR 0166 it shows the replay's change.
- A match that stops counting (voided, disputed, held) loses its change in this list, though its live update row stays in the rating history. If it counts again, the stored change shows again. Since ADR 0166 that is so only until a replay runs without the match. After that, the change shows once a replay has rated the match again.
- The list's item schema is now `MyMatchOut`, not `MatchOut`. Every `MatchOut` field is still there, so a client reading only those fields is unaffected.

## Alternatives considered

- **The change in the match's own rating format (mixed, men's, or women's doubles for a category match).** Rejected by the owner on PR #495.
- **A change on every `MatchOut`.** Rejected: other responses show matches to Accounts that did not play in them, and another player's change, next to their match history, needs its own visibility decision (ADR 0073 limits which match codes another Account sees).
- **Recompute the change from consecutive history rows.** Rejected: hard rule 2, and it would not match the stored delta.
