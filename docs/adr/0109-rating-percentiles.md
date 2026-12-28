# 0109. Rating percentiles among players in rankings

- Status: Accepted
- Date: 2026-12-06
- Updated: 2026-12-21 (#729: a format needs 20 players in its population, not 5)
- Amends: [ADR 0048](0048-account-deletion.md) (Account deletion deletes the stored percentiles), [ADR 0051](0051-player-data-export.md) (the export leaves percentiles out), [ADR 0077](0077-leaving-rankings.md) (`ranking_visibility` also decides the percentile), and [ADR 0108](0108-rating-lookup-cache.md) (a shared cache scope)
- Amended by: [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) (#535: a player aged 13 to 17 has no percentile only while the before-18 `ranking_visibility` lock keeps them out of rankings)
- Amended by: [ADR 0143](0143-public-network-stats.md) (#580: the public network stats hold a rounded count of rated players, a wider population than a percentile's; the rating lookup still holds no count)
- Amended by: [ADR 0153](0153-rules-for-community-stats.md) (#720: community charts about players count the same population, and the rating spread shows it in rounded counts, and the charts by age, division, and state count only its players who also show that detail, and give size ranges, never a count; the rating lookup still holds no count; the rating spread, #723, and the ratings by age and by division, #733, are built, and the state chart is not yet)
- Amended by: [ADR 0169](0169-open-reports-its-own-late-scheduled-jobs.md) (OPEN itself reports a stopped refresh, not a Sentry cron monitor)
- Amended by: [ADR 0168](0168-where-a-player-stands-in-their-group.md) (#738: one more read of `ranking_visibility`, the player's own, only to say why they have no group standing; `percentile_population()` still decides who counts)

This answers issue #57. It builds on [ADR 0074](0074-player-rankings.md) and [ADR 0077](0077-leaving-rankings.md) (who appears in a ranking), [ADR 0103](0103-singles-and-doubles-are-the-only-official-ratings.md) (singles and doubles are the only official ratings), and [ADR 0108](0108-rating-lookup-cache.md) (the rating lookup cache). It amends ADR 0048, ADR 0051, ADR 0077, and ADR 0108 as listed above.

## Context

A percentile helps a player understand where a rating sits in the community. The issue asks for one per rating format, among players who are not provisional and have not opted out, refreshed by a periodic task, cached, and returned by the rating lookup, always between 0 and 100.

A percentile depends on every other player's rating. So its population needs the same care as a ranking: a player who left rankings, or a player aged 13 to 17, must not be counted and must not get one. ADR 0074 decision 1 adds no "my position" field, so a percentile must not turn into one. And it must never compute or adjust a rating (hard rule 2).

## Decision

- **Only singles and doubles.** A percentile exists only for the two official ratings. The mixed, men's, and women's doubles category stats never have one.
- **The population is the ranking population.** For each format it is `ranking_candidates(format)` (the one eligibility function: established, a birth year and month, an active Account, `ranking_visibility` at "Signed-in players"), with provisional ratings left out (replayed, with no live update since). It has no area. It reads no age: a player aged 13 to 17 is out because their `ranking_visibility` starts private and cannot widen before 18 (ADR 0097), so nothing changes on an 18th birthday. No other code reads a ranking setting.
- **The value.** The share of the other players in the population whose stored rating is strictly lower, as a whole number: `(lower * 100) // (population - 1)`. It runs from 0 to 100; exactly equal ratings get the same value, a rating gets 100 only when it is above every other rating in the population, and 0 when no other rating is lower (so a population of equal ratings all get 0). It is integer math over a count of stored values, so nothing is rounded and no rating is computed.
- **A minimum population.** A format with fewer than 20 players in its population (`PERCENTILE_MINIMUM_POPULATION`) stores no percentile. A percentile among five players says little and comes close to naming a rank. The area ranking minimum stays 5, because it guards a different thing: a list of the players in one area.
- **Stored by a periodic refresh.** `refresh_percentiles()` in `apps/ratings/percentiles.py` runs from the `refresh-rating-percentiles` beat entry every 15 minutes on the `ratings` queue. It stores the values in `ratings.RatingPercentile` (one row per player and official format; Account deletion, and so the under-13 removal, also deletes a player's rows at once), writes only the rows that changed, deletes the rows of players who left a population, and serializes on a transaction advisory lock. It logs counts only.
- **Shown only while the player is in the population now.** The lookup shows a stored value only when the player's current rating still passes the population filter, checked live in the same query. A player who leaves rankings, turns provisional, or whose Account becomes inactive gets null on the next request; their own cache scope is already cleared by those changes (ADR 0108). Other players' values move at the next refresh.
- **Cached with the lookup.** The lookup's cached answer also depends on a shared scope, `ratings:percentiles` (`PERCENTILES_SCOPE`), which the refresh clears after commit only when it changed something. `KEY_VERSION` moves to 3 (after ADR 0110's move to 2) because the answer's shape changed.
- **Where it appears.** Only in the rating lookup (`get_player_ratings`), as `percentile` on each rating, the same for every viewer: the player, another Account, and a preview with `view_as`. Not in partner reads, player search, rankings, or the data export: it is derived from other players' ratings and recomputed every refresh, and the export already holds the player's ratings. No response holds a rank, a position, or a population count.

## Consequences

- One new table, created by an additive migration, filled by the first refresh. No data migration.
- The minimum was 5 before #729. The first refresh after that change deletes the values stored for a format that is now under the minimum, so they can show for up to one refresh interval after the deploy.
- Other players' percentiles can lag a change by up to one refresh interval: a rating change, a player leaving the population, or a format falling under the minimum shows only after the next refresh. If the beat entry stops, stored values stay until it runs again; OPEN reports a beat entry that is late or keeps failing (ADR 0169), so a stop is noticed.
- A live update makes a player's rating provisional until the next replay, so an active player's percentile is often null for a while after a match, and they drop out of others' populations until then.
- What a null reveals. On an established rating that is not provisional, in a format with 20 or more players, a null tells other signed-in Accounts that the player left rankings or is aged 13 to 17. That is the same privacy choice ADR 0077 already accepts a ranking reveals, and player search already reveals the same about anyone who is not in it; it never reveals a value or an age.
- What a value reveals. With up to about 100 players in a population, each value step is one place, so a percentile and the population size can be worked out. A population that small is usually all within the ranking's depth (`RANKING_DEPTH`, 100), which already lists each player's rank, since every player in it is also in the ranking. With more players, values cover several places and give only a band. No response states a rank or a count.
- Leaving rankings now also removes the player's percentile; the description of `ranking_visibility` and of the field says so.
- The lookup reads the percentile in its existing ratings query, so its query count does not change. The lookup answers with a new schema, `PlayerRatingLookupOut` (items `LookupRatingOut`), because `PlayerRatingsOut` is also a partner read's schema and must stay without a percentile.

## Alternatives considered

- **Compute it on each lookup.** Rejected: it counts the whole population on every cache miss, and the issue asks for a periodic refresh.
- **Every rated player, ignoring the ranking settings.** Rejected: it would count players who left rankings and players aged 13 to 17 in a number shown to others.
- **Category formats too.** Rejected: they are stats, not official ratings (ADR 0103), and have no ranking population.
- **A rank or "my position".** Rejected by ADR 0074 decision 1.
- **A per-player cache clear on each refresh.** Rejected: one shared scope is one delete, and a refresh that changes nothing clears nothing.
