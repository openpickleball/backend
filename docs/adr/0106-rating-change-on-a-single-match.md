# 0106. The rating change on a single match

- Status: Accepted
- Date: 2026-12-06
- Amended by: [ADR 0156](0156-rating-change-on-a-players-match-list.md) (#787: `list_player_matches` also carries a `rating_change`, the listed player's; `get_match` still shows only the viewer's own)
- Amended by: [ADR 0166](0166-explain-a-rating-change-from-the-newest-calculation.md) (#501, #702: `get_match` returns `MyMatchPageOut`, which adds `rating_change_explanation`, and the change comes from the match's current engine update)
- Amended by: [ADR 0170](0170-shown-ratings-never-below-2.md) (#863: a change on a rating from parameter set `v2` on is the difference of two shown ratings, not the engine's `delta`)

This answers issue #500. It amends [ADR 0101](0101-rating-change-on-my-matches.md), which limited `rating_change` to the player's own match list, and builds on [ADR 0015](0015-first-party-match-endpoints.md) (who reads one match).

## Context

ADR 0101 put `rating_change` on each item of `GET /api/v1/me/matches` only. The app also opens a match on its own page, from an email link, a bookmark, or a notification, through `GET /api/v1/matches/{code}` (`get_match`). That read returned `MatchOut`, so the match page could not show the change unless it came from the list.

`get_match` already shows a match only to the players who played in it (ADR 0015). Every other Account gets the unknown-code 404. So everyone it answers is a player whose own change the list already shows them.

## Decision

- **`get_match` returns `MyMatchOut`.** Its 200 response is the same schema the list's items use: `MatchOut` plus `rating_change` (`MatchRatingChangeOut`: `delta`, `provisional`, `demonstration`). No second shape.
- **The same value and the same null rules as the list.** The change is read with `apps.ratings.match_changes.viewer_rating_changes(viewer, [match.pk])`: the viewer's own `live_update` rating history row for the match, in `singles` or overall `doubles`, with a stored delta, for a match that counts now. It is never computed (hard rule 2). Every null case of ADR 0101 applies unchanged. Since ADR 0166 the change and its explanation come from one query on the match's current engine update, through `apps.ratings.explanations.own_match_change`.
- **Only the viewer's own change.** The read filters on the viewer's own Account, so a participant with no row of their own gets null even when another player in the match has one. Who may read the match does not change: a non-participant still gets 404. If a later decision widens that read, the field still never shows another player's change.
- **No other match response changes.** The operations that change a match (confirm, dispute, correct, and the rest) still return `MatchOut`, without `rating_change`.

## Consequences

- The match page shows the same change as the list, whether it was opened from the list or directly.
- `get_match` reads one more query, the rating change.
- A client reading only `MatchOut` fields from `get_match` is unaffected: every one of them is still there. The OpenAPI component of its 200 response is now named `MyMatchOut`, so a generated client sees a new type name.

## Alternatives considered

- **Add `rating_change` to `MatchOut`.** Rejected, for ADR 0101's reason: other responses show matches to Accounts that did not play in them. A player's match history shows to any signed-in Account (ADR 0097), and the change operations return `MatchOut` to members of an Event's Organizer who may not have played.
- **A new schema for the single read.** Rejected: the issue asks for the same field the list sends, and `MyMatchOut` already describes a match the viewer played in.
