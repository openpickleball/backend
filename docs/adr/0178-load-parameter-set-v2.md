# 0178. Load parameter set v2, and never compare a v1 rating with a v2 one

- Status: Proposed (built in issue #881)
- Date: 2026-12-29
- Amends: [ADR 0135](0135-webhook-events-outbox.md) (`old_rating` is null across a change of set), [ADR 0145](0145-rating-change-emails.md) (the email then says only the new rating), [ADR 0146](0146-match-prediction.md) (the engine's default rating is 3.0 now), and [ADR 0170](0170-shown-ratings-never-below-2.md) (what it left to issue #881 is built)

This is the decision record for issue #881.

## In short

- **`OPEN_ENGINE_PARAMETER_SET` is `v2`.** It is still a fixed value in code.
- **It is a change of units, not a more accurate rating.** The chances to win are the same as before, up to rounding and the ends of the scale.
- **OPEN never compares a `v1` rating with a `v2` one.** It sends no change worked out from the two, and no old rating beside a new one as a before and after. "Where both sets can still be seen" below has the limits.
- **It needs one full replay,** and it must be live before any match counts in production.

## Context

Engine 1.2.0 has the parameter set `v2` ([the engine's record](https://github.com/openpickleball/engine/blob/v1.2.0/docs/parameters.md)). It is `v1` in other units:

| | `v1` | `v2` |
| --- | --- | --- |
| A new player starts at | 3.5 | 3.0 |
| One point between two teams, in a side-out game | About 11-1 | About 11-4 |
| The same gap in strength | 1 | 2.28 |
| Lowest stored rating | 2.0 | 0.0 |
| Highest stored rating | 8.0 | 8.0 |
| Parameter fingerprint | `f9149f3c38a01efc` | `90cd033631e6dc04` |

The two claims in the engine's changelog were checked with the released packages and made-up matches. A snapshot that 1.1.0 saved does not load in 1.2.0, with either set. A `v1` snapshot that 1.2.0 saved does not load with `v2`. So the move needs a full replay.

## Decision

### Never compared

Ratings from two sets are in different units, so a pair of them looks like a jump that never happened. The set stored with each rating decides.

| Place | When the rating before is from another set |
| --- | --- |
| Season and month recap | `before` is null. `first_rated` keeps its true value. Never a different row instead: it would not be the last rating before the period |
| `rating.updated` webhook | `old_rating` is null. `old_reliability` is still sent, because reliability has the same scale. A first rating has both null, so the two cases can be told apart. The payload version stays 2: the field was nullable already, and it means the same |
| Rating change email | "Now 3.12", the words a returned rating already gets |
| Change on a match or in the history | Null, as ADR 0170 decided |
| Group standing | `unavailable` until the next monthly release of the charts, as ADR 0168 and ADR 0170 decided |

A webhook for a rating that a replay removed keeps the old pair, since there is no new rating beside it.

### Where both sets can still be seen

This matters only if a rating was stored under `v1`. Production has none, and the order below keeps it so. That is why each of these is accepted.

- **The rating history.** The stored row names its set, but the answers for players and for partners do not. They list `v1` and `v2` rows one after another. A null `delta` does not mark the change of scale, because every replay row has one. So nothing in the answer tells an app where the scale changes. The history is append-only (hard rule 3), so the `v1` rows can't be converted or taken out.
- **The data export.** One `rating.change` event can hold a `v1` rating before and a `v2` one after. Each half names its set, and so does each row of the export's rating history. The export gives the record as it was made.
- **The community rating charts.** One released under `v1` stays until its next weekly or monthly release. Its answer does not name the set, so an app that marks a player's `v2` rating in it marks the wrong band. It passes by itself, and staff can withdraw the chart sooner (`docs/engine.md`).
- **Between the deploy and the recompute,** some lists and averages can mix the two (Consequences).

### Rating gap groups

The steps of the highlights were 0.1 and 0.3, in `v1` units. They are 0.25 and 0.7 now. Exactly the same steps would be 0.228 and 0.684, and these are the nearest easy numbers. The chance to win a side-out game to 11 for a team rated that much lower, from the engine:

| Step | `v1` | `v2` |
| --- | --- | --- |
| End of `even` | 0.1: 39% | 0.25: 38% |
| End of `higher` | 0.3: 20% | 0.7: 19% |

So the groups mean about the same as before, and `higher` still begins just under the 40 percent line of an upset. The API sends the steps, so an app that builds its words from them needs no change.

### The bands and the margin of the community charts stay

Two more numbers in rating points were looked at and kept:

- **The 0.5 bands of the rating spread, from 2.0 to 8.0 (ADR 0153, CS9).** They are steps on the scale people see, which still runs from 2.0 to 8.0. They say how many players have ratings near a number, not how strong one player is against another. A band now covers a smaller gap in strength. The rule that merges small bands does not depend on the units.
- **The 0.05 margin of group standing (ADR 0168).** It covers the rounding of the chart's numbers, which are rounded to one decimal in any units.

### The published predictions stay

`GET /api/v1/insights/predictions` shows a table from a public report. Its settings were tuned for that test (fingerprint `e0430f2abfbe59de`). They were not `v1`, and they are not `v2`. So `production_configuration` stays false, and the limit "They are not the settings OPEN uses now" stays true. No evaluation of `v2` is published, so there is nothing to put in its place.

### Order

`v2` goes live in one release with the shown ratings (#863), and the recompute runs at once. `docs/engine.md` has the steps. Both must be done before the pilot opens and before any match counts in production. Rating history is append-only, so a `v1` row would stay for good. On 2026-12-29 no match had counted there.

## Consequences

- Every rating stored from now on has `params_version` `v2`.
- Ratings can go below 2.0 in the database. OPEN sends the shown rating (ADR 0170).
- "A one-point gap means about 11-4" holds from 2.5 up only. Text for players and partners must not promise it below that.
- Between the deploy and the recompute, a match is rated under `v2` at once when no player in it has a stored `v1` rating in a rating format it updates. The others are still on `v1`. These can then mix the two, and the recompute clears all of it:
  - The average of a player's opponents' ratings.
  - Rankings. They sort the stored ratings and do not look at the set. A `v2` rating must first become established to be listed.
  - Highlights. The gaps of `v1` matches are sorted by the `v2` steps, and the best wins are in order across both sets.
  - The match map, which lists opponents' ratings from both.

  Percentiles and the community rating charts do not mix them, because they leave out provisional ratings, and a live update makes a rating provisional. This is why the recompute runs at once, and why it comes before any match counts.
- The next change of units needs the same review: the rating gap steps, the bands of the rating spread, the margin of group standing, the made-up levels in `apps/devdata/insights.py`, and `scripts/compare_improvement_measures.py`. Tests tie the made-up levels and the script to the loaded set.
- The comparison of improvement measures was run again with `v2`. Its recommendation did not change ([results](../insights/05-improvement-results.md)).

## Alternatives considered

- **Convert the stored `v1` ratings.** Rejected: ratings come only from a replay (hard rule 3), and history is append-only.
- **Send both ratings and name the set of each.** Rejected: an app that shows two numbers will show them as a change, and most apps would not read the set.
- **Keep the gap steps at 0.1 and 0.3.** Rejected: "even" would hold much closer matches than before, and most matches would be in the two outer groups.
- **Choose the set with an environment variable.** Rejected: a new set needs a full replay and a review of the places above, so it is a reviewed code change.
