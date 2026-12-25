# 0103. Singles and doubles are the only official ratings

- Status: Proposed
- Date: 2026-12-05

This answers issue #499. It amends [ADR 0024](0024-engine-match-type-confirmers-and-rating-format.md), [ADR 0031](0031-rating-lookup-and-history.md), [ADR 0074](0074-player-rankings.md), [ADR 0077](0077-leaving-rankings.md), [ADR 0097](0097-match-and-rating-history-visible-to-signed-in-players.md), and [ADR 0101](0101-rating-change-on-my-matches.md), and touches [ADR 0009](0009-personal-data.md), [ADR 0018](0018-player-search-by-display-name.md), [ADR 0051](0051-player-data-export.md), [ADR 0073](0073-player-stats-and-the-match-behind-each-rating-change.md), [ADR 0080](0080-profile-age-group-and-gender-division.md), and [ADR 0086](0086-partner-rating-reads.md) where they treat a doubles category value as a rating or list a category ranking.

## Context

The engine rates every match in a rating format: `singles`, `doubles`, `mixed_doubles`, `doubles_men`, or `doubles_women` (ADR 0024). A doubles match in a category also updates overall `doubles`. The backend served all five side by side, called each one a rating, and offered a ranking in each (ADR 0074, ADR 0077).

The maintainer decided on #499 that OPEN has exactly two official ratings: singles and overall doubles. The mixed, men's, and women's doubles values are stats, not official ratings. A ranking presents a value as a standing, not a stat, so the maintainer also decided that rankings exist only for the two official ratings (the comment on #499).

ADR 0101 already follows the rule: each doubles match shows the change to overall doubles.

The repository did not record any of this, and some of it read the other way.

## Decision

1. **Two official ratings.** The official OPEN ratings are `singles` and overall `doubles`. In code they are `OfficialRatingFormat` and `OFFICIAL_RATING_FORMATS` in `apps/matches/models.py`. The values in `mixed_doubles`, `doubles_men`, and `doubles_women` are Category Stats (see `CONTEXT.md`).
2. **The engine is unchanged.** It still computes every format (hard rule 2). The backend still stores, replays, and exports each one. This record changes how the backend presents them, not the math.
3. **An `official` flag.** Every rating item and rating history item in the API carries a required `official` boolean: true for `singles` and `doubles`, false for the three category formats. That covers `RatingOut` (the rating lookup, player search results, and partner reads), `RatingHistoryItemOut`, `PartnerRatingHistoryItemOut`, and the data export's rating and history items, which extend them. Its description says the category values are stats, not official OPEN ratings. The flag is additive: no field is removed, and the app still gets every value it got before.
4. **Descriptions say "category stats".** Every operation and schema that serves a category value calls it a category stat, not an official rating. Who sees a category value does not change: ADR 0097's rule (another Account sees one only while `gender_division_visibility` shows it the division) and `SHARED_KEYS` stay as they are.
5. **Rankings for singles and doubles only.** `GET /api/v1/rankings` takes `rating_format` as `OfficialRatingFormat`, so `mixed_doubles`, `doubles_men`, and `doubles_women` get a 422 from the schema. `RankingOut.rating_format` uses the same enum. `ranking_candidates()` also refuses any other format with a fixed-text `ValueError`, so no later caller can list a category ranking. `DIVISION_FORMATS` is gone.
6. **`division_ranking_visibility` is deprecated.** It covered the men's and women's doubles rankings, which no longer exist. It moves to `DEPRECATED_PRIVACY_SETTINGS`, as ADR 0097 did for its retired settings. The API no longer offers it: `PrivacyIn` refuses it as an unknown field (422), and `PrivacyOut` and the data export's privacy object leave it out. `update_privacy()` and `visible_to()` refuse it. Nothing reads it. `create_player()` still writes it as before, and Account deletion still sets it private, so code running during the deploy behaves as it did. Its column and check constraint stay in this release, and a later release drops them. No migration is needed now. The data export drops a key, so its `format_version` goes from `"2"` to `"3"`, as ADR 0097's removal did from `"1"` to `"2"`.
7. **Partners get no more.** Partner reads still return only `singles` and `doubles`, so every partner rating item carries `official: true`.

## Consequences

- The app can tell official ratings from category stats with one field, and show the stats apart.
- A client that asks for a category ranking now gets 422. A client that sends `privacy.division_ranking_visibility` now gets 422, as for ADR 0097's retired settings. The frontend needs to drop both before this deploys.
- No ranking lists players by gender division any more. The bulk view of divisions that ADR 0074 decision 4 and ADR 0077 accepted, behind the division setting, is gone.
- The deprecated column stays until a later release drops it, with its own migration.
- Player search still shows another Account only `singles` and `doubles`. Its reason is unchanged (a category value names the gender division), and it no longer has a ranking to compare with.
- Rating history, stats, the data export, and the engine keep every format, so nothing a player could see before is lost.

## Alternatives considered

- **Drop the category values from the API.** Rejected: the app uses them, and the issue asks not to remove data the app uses.
- **Keep category rankings, labeled as stat rankings.** Rejected by the maintainer: a ranking presents a value as a standing.
- **Drop the `division_ranking_visibility` column now.** Rejected: code running during the deploy still reads it.
