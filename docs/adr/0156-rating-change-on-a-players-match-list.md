# 0156. The rating change on a player's match list

- Status: Accepted
- Date: 2026-12-23
- Amended by: [ADR 0166](0166-explain-a-rating-change-from-the-newest-calculation.md) (#702: the player reading their own list gets the change from the match's current engine update, so a replay can move it; everyone else, the preview included, still gets what this record says)
- Amended by: [ADR 0170](0170-shown-ratings-never-below-2.md) (#863: a change on a rating from parameter set `v2` on is the difference of two shown ratings, not the engine's `delta`)

This answers issue #787. It amends [ADR 0073](0073-player-stats-and-the-match-behind-each-rating-change.md) (which rating changes another Account can tie to a match), [ADR 0101](0101-rating-change-on-my-matches.md) and [ADR 0106](0106-rating-change-on-a-single-match.md) (which match responses carry `rating_change`). It also adds a way to learn what [ADR 0024](0024-engine-match-type-confirmers-and-rating-format.md), [ADR 0080](0080-profile-age-group-and-gender-division.md), and [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md) keep out of the API's answers: a doubles match's category.

## Context

A player's profile lists their matches (`GET /api/v1/players/{code}/matches`, `list_player_matches`) but never said what each one did to their rating. ADR 0101 put `rating_change` on the player's own list only, and left another player's change for its own visibility decision.

The project owner made that decision on 2026-12-23: every match shows how it changed the player's rating, singles and doubles, even when there was no change.

## Decision

- **Each match on a player's list carries that player's change.** Each item of `list_player_matches` is a `PlayerMatchOut`: `MatchOut` plus `rating_change` (`MatchRatingChangeOut`: `delta`, `provisional`, `demonstration`). The change is the listed player's, never the viewer's, also when the viewer played in the match.
- **The stored value, never computed.** It is the player's own `live_update` rating history row for the match: `singles` for a singles match, and overall `doubles` for every doubles match, never a category row (ADR 0101, hard rule 2). Since ADR 0166 this is what everyone but the player gets. The player reading their own list gets their delta in the match's current engine update, as on `list_my_matches`.
- **0 is sent as 0.** A match that left the rating the same has a stored delta of 0. Null means "no change can be shown", never "no change".
- **When it is null.** The match does not count now (pending, disputed, voided, or held). Or no live update row of the player names the match in that format: not applied yet, or rated only by a replay. Or that row has no stored delta. Or the next rule hides it. Since ADR 0166, the player themselves also gets a change for a match only a replay rated.
- **Inactive Accounts (proposed in the issue, built as the default).** Anyone but the player gets null when another player in the match has an inactive Account. The viewer's own Player counts as shown. This is the rating history's rule for a singles match code (ADR 0073, ADR 0097), asked for every other player in the match: the change, the scores, and the public engine config would let a viewer solve for the rating of a player whose ratings they may not look up. One helper, `apps.ratings.stats.others_with_hidden_ratings`, answers it for both reads. The player always gets their own change.
- **The preview.** `view_as=signed_in` (ADR 0098) gives what another signed-in player gets.
- **One query per page.** `apps.ratings.match_changes.player_rating_changes` reads the changes of a whole page.
- **Nothing else changes.** `list_my_matches` and `get_match` still carry the viewer's own change. The rating history still gives no doubles match code to anyone but the player. No partner operation carries a change.

## The cost: a doubles match's category, and gender divisions

ADR 0073 never told another Account which doubles match caused a change, because a match's category names its players' gender divisions. Now a viewer can work it out:

1. The match list ties the overall `doubles` change to the match.
2. The same change is an overall `doubles` row in that player's rating history, with its time.
3. The live update wrote the category row at the same time. The rating history shows that row while the player's `gender_division_visibility` allows it. Its format is the match's category.

Men's or women's doubles names the gender division of all four players. Mixed doubles says that each team has one of each, so a known division gives that player's partner's, and other information can give the rest.

It takes only one of the four players to show their division. So this reveals the division of players who hide their own, and of players aged 13 to 17, whose setting is locked to only the player (ADR 0097).

The owner chose doubles as well as singles with this cost stated.

## Consequences

- `gender_division_visibility` still decides what OPEN shows about a player on their profile, in their category stats, and in their history. It no longer keeps their division from being worked out from another player's history.
- A match rated only by a replay shows null. #702 changed that for the player's own matches only (ADR 0166). Everyone else still gets null, because one replay's changes all fit together: they would show which match set a `doubles` peak, whose date [ADR 0079](0079-peak-ratings.md) withholds. Showing others the newest change needs its own decision by the owner.
- When a player's Account becomes inactive, the matches they played lose their change on the other players' lists. Each of those players still sees the change on their own list.
- A client reading only `MatchOut` fields is unaffected. The OpenAPI component of each item is now `PlayerMatchOut`, so a generated client sees a new type name.

## Alternatives considered

- **Singles only.** It avoids the cost above. Rejected by the owner.
- **Put `rating_change` on `MatchOut`.** Rejected for the reason in ADR 0101: every match response would carry it, and most have no listed player.
- **Reuse `MyMatchOut`.** Rejected: its text says "your rating", and here the player is usually someone else.
