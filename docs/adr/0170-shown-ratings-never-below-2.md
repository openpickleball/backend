# 0170. No rating shown below 2.0: the backend keeps the real rating and sends a shown one

- Status: Accepted (approved by the maintainer on 2026-12-29; built in issue #863)
- Date: 2026-12-27
- Amends: [ADR 0025](0025-rating-state-history-and-replay-provenance.md) and [ADR 0031](0031-rating-lookup-and-history.md) (a rating is stored as the engine gives it, but sent as its shown rating), [ADR 0073](0073-player-stats-and-the-match-behind-each-rating-change.md), [ADR 0101](0101-rating-change-on-my-matches.md), [ADR 0106](0106-rating-change-on-a-single-match.md), [ADR 0156](0156-rating-change-on-a-players-match-list.md), [ADR 0160](0160-simulating-how-a-score-moves-a-rating.md), and [ADR 0166](0166-explain-a-rating-change-from-the-newest-calculation.md) (a change is the difference of two shown ratings, not the engine's `delta`), [ADR 0051](0051-player-data-export.md), [ADR 0079](0079-peak-ratings.md), [ADR 0086](0086-partner-rating-reads.md), [ADR 0135](0135-webhook-events-outbox.md), [ADR 0145](0145-rating-change-emails.md), [ADR 0153](0153-rules-for-community-stats.md), and [ADR 0168](0168-where-a-player-stands-in-their-group.md) (each uses shown ratings), and [ADR 0074](0074-player-rankings.md) and [ADR 0146](0146-match-prediction.md) (order and chances rest on the real ratings, and the ratings beside them are shown)
- Amended by: [ADR 0178](0178-load-parameter-set-v2.md) (#881: `v2` is loaded, and a recap, an email, and a webhook leave out a rating from another parameter set)

This is the decision record for issue #863. The maintainer chose the rule on 2026-12-26, and this record does not reopen it. It adds where the rule applies, what happens to stored ratings, and what the engine must provide.

## In short

- **The engine provides the function, and the backend applies it when it sends a rating.** An app shows what it gets.
- **Stored ratings do not change.** The database keeps the engine's real rating. No column is added, and no stored row is rewritten.
- **It starts with parameter set `v2`.** A rating calculated under `v1` is sent as it is today.
- **It needs an engine release that has `shown_rating`.** Engine 1.2.0, released on 2026-12-29, is the first, and the backend pins it.
- **Issue #881 (load `v2`) needs all of #863 built, not only this record.**

## What the maintainer decided

The maintainer answered yes to all three questions on 2026-12-29 ([issue #863](https://github.com/openpickleball/backend/issues/863#issuecomment-8192448394)).

1. **Approve this record?** Yes.
2. **Is it right that the player's data export holds only the shown rating?** Yes, as #863 says. It means that for a player below 2.5, the file does not hold the exact number OPEN stores. The export's document would say so and link the public formula, which gives the real number back. The other choice was to add the real rating under its own name, which breaks #863's rule that no export holds a rating below 2.0.
3. **In doubles, is an opposing team's rating the average of its players' shown ratings?** Yes. It is how #863 words the averages, and it matches the numbers people see. It also has a side effect: see "Averages".

## Context

Under parameter set `v1` the engine cuts every rating off at 2.0. Set `v2` (openpickleball/engine#249) moves that minimum to 0.0, because on its wider scale the cut makes predictions worse. The backend sends each rating as the engine gave it, so with `v2` it could send 1.4. The maintainer decided that no player sees a rating below 2.0.

### The rule

```
shown = real                                 when real >= 2.5
shown = 2.0 + 0.5 * exp((real - 2.5) / 0.5)  when real < 2.5
```

A shown change is the shown rating after minus the shown rating before, each to two decimals:

| Real rating | Shown rating | Shown change |
| --- | --- | --- |
| 1.80 to 1.81 | 2.12 to 2.13 | +0.01 |
| 1.50 to 1.52 | 2.07 to 2.07 | 0.00 |
| 1.98 to 2.03 | 2.18 to 2.20 | +0.02 |
| 2.04 to 1.95 | 2.20 to 2.17 | -0.03 |
| 2.48 to 2.53 | 2.48 to 2.53 | +0.05 |

The formula is here to explain the decision. The backend never holds a copy of it (hard rule 2).

## Decision

### Where it applies

| Place | What it does |
| --- | --- |
| Engine | Provides `shown_rating`. Its own minimum in `v2` stays 0.0, and its ratings, updates, and predictions stay real |
| Backend | Stores the real rating. Turns it into the shown one when it builds an answer, an event, an email, a card, a chart, or an export |
| App, partner, or website | Shows the number it gets. It never needs the formula |

Inside the backend:

- **One place.** One module in `apps/ratings` gives the shown rating and the shown change. Everything that sends a rating uses it. It calls the engine through `apps/ratings/engine_adapter.py`, which stays the only module that imports the engine.
- **Real for deciding, shown for sending.** Replays, live updates, predictions, ranks, percentiles, and the choice of a peak use the real rating. A shown rating is never stored on a rating row or given to the engine.
- **The parameter set of the row decides.** Each rating row names its set. A `v1` row is sent as stored, and every later set goes through `shown_rating`. The check is on the row, not on the setting, because between a deploy and the recompute the stored ratings are still the old set's. A match update names its set through its replay. One from a live update has no replay, so its set is read from the rating history rows of the same match and format, which are written with it. Never guess it from the newest replay or the setting: right after `v2` is deployed, a match between players who have no rating yet is rated live under `v2`, while the newest replay is still `v1`.
- **The rating is sent as the function returns it,** with no rounding by the backend. From 2.5 up that is the stored number. An app shows two decimals, as today.
- **A change on a `v1` row stays the engine's `delta`,** as today. What follows is for later sets.
- **The change is worked out from numbers at two decimals,** rounded with `two_decimals` in `apps/ratings/display.py`, the same way as the card and the email. So it always agrees with the two ratings when they are shown at two decimals. This holds above 2.5 too: from 3.004 to 3.006 is 3.00 to 3.01, so the change is +0.01, where today it is 0.002.

### What each place sends

| Place | Under `v2` |
| --- | --- |
| Rating lookup, player search, rankings, match predictions, partner reads | The shown rating, through `rating_out` and the ranking entry |
| Rating history, for the player, other players, and partners | The shown rating, and `delta` as the shown change (see "The rating before a change") |
| Peak ratings, for players and partners | The highest real rating is picked, then sent as shown. The order is the same, so it is the same match |
| Change on a match (`list_my_matches`, `get_match`, `list_player_matches`) | The shown change. Who gets it, and from which calculation, stays as in ADR 0166 |
| The words that explain a change | The direction comes from the real change. "By less than 0.01" is used when the shown change is 0.00. The expected share of points does not change |
| Average partner and opponent ratings | The average of the shown ratings |
| Highlights and match map | `opponent_rating` is shown. The chance to win, and so which match is an upset, stays real |
| Score simulation | `change` is the shown change. The adapter has to return the caller's rating before and after, because the change alone is not enough. It still returns nothing about another player. The words for a win that lowers the rating are used when the real change is below 0. When the shown change is then 0.00, they say that it lowers the rating by less than 0.01 |
| Match prediction | The chance comes from real ratings. The ratings beside it are shown |
| Rankings | Order, ties, and ranks go by the real rating. Two players can both show 2.01 with different ranks, as two with 3.412 and 3.414 can today |
| Percentiles | No change. They count stored ratings, and a percentile is not a rating |
| Season and month recaps | The ratings before and after are shown |
| Event recap, milestones, activity, summary, frequent opponents, results against what the rating predicted | No change: they send no rating |
| The estimated rating a player gives at signup | No change: it is the player's own guess, from 2.00 to 8.00, not a rating |
| Community charts | The caller passes shown ratings to `disclosure.py` |
| Group standing | Shown rating against shown chart (see below) |
| Webhooks | `rating` and `old_rating` are shown, each by its own row's set. "Did a value change?" compares the values as sent. The payload version stays 2: the field is still the player's rating, the same as in the partner reads |
| Rating card and rating change email | The shown rating, to two decimals. The email leaves out a rating whose two numbers look the same, as today, so a real change from 1.50 to 1.52 is not in it |
| Data export | The shown rating and change, also inside the player's own `rating.change` Audit Events, whose stored values are real. `rd` stays as stored |
| Audit log in the admin | The real rating, as recorded. Only staff see it, and it is the record of what was stored |
| Operations page, network stats, public rating status | No change: they send counts, dates, and versions |
| Engine Dataset and Evaluation Export | No change: they hold matches and no rating. Whoever uses them calculates real ratings with the engine |

### The rating before a change

- **From a match update:** the row holds the real rating before and after, so both can be turned into shown ratings.
- **From the rating history:** a row holds only the rating after and the engine's `delta`. The rating before is the player's previous history row in that format. It is always from the same parameter set, because a live update refuses to continue from another one. With no previous row, or after a removal, it is the rating after minus `delta`, rounded to the 3 decimals the engine gives a rating (`delta` has 5). The engine's starting rating is not used, because a doubles category can start from the player's doubles rating.
- Under `v2`, a change the backend can't tie to two real ratings is null. It never falls back to the real `delta`.

### Averages

An average is taken over shown ratings, so it can't be below 2.0 and it matches the numbers people see. Below 2.5 it is not the average the engine compares. Two things follow in the highlights:

- **Best wins** are sorted by the `opponent_rating` that is sent. Otherwise the list could look out of order in doubles.
- **Rating gap groups** use the real ratings, like the chance to win. So a match against a team shown at 2.18 by a player shown at 2.04 can be in the "much higher" group: the real ratings are 2.0 and 1.2.

### Community charts

`disclosure.py` refuses a rating outside 2.0 to 8.0. With real ratings, one ranked player below 2.0 would stop the whole weekly release, the match charts included. One who shows their age or division would stop the monthly one too. With shown ratings nothing is out of range, and the module, its bands, and its limits do not change. A median and a middle half are single picked ratings, never averages (CS13), so the picked player is the same.

### Group standing

[ADR 0168](0168-where-a-player-stands-in-their-group.md) compares the player's stored rating with two numbers of the released chart. Once the chart holds shown ratings, **the player's shown rating is compared, never the real one.** Both sides are then on one scale.

- The answer still never claims too much. A higher shown rating always means a higher real rating. In 3,000 made-up pairs of groups with many players below 2.5 (749,158 players, the real chart code, and the engine's function), no answer was too high.
- Comparing the real rating would be wrong in the other direction: 58,697 of those players would get a lower answer than they should.
- Below 2.5, ratings are closer together, and the margin of 0.05 stays. So more players near the bottom of the scale get "Around or below the middle".
- The version check already keeps a `v1` rating away from a `v2` chart, and the other way around.

## Ratings that are already stored

Nothing stored is converted. "Recompute" below is the `recompute_ratings` run after `v2` is loaded (`docs/engine.md`).

| Stored data | Holds | What the recompute under `v2` does | What is sent |
| --- | --- | --- | --- |
| Current ratings (`RatingState`) | Real | Replaces every value with the `v2` one | `v1` rows as stored until then, shown after |
| Rating history (`RatingHistory`) | Real, append-only | Adds one replay row per rating. Old rows stay, and still say `v1` | Each row by its own set. A `v1` row keeps its `v1` number |
| Changes on matches and peaks (`MatchUpdate`) | Real, before and after | Deletes and rebuilds every row, so peaks are all from `v2` | Shown. A peak is never stored on its own |
| Engine state (`EngineSnapshot`) | Real | Fills a new row for `v2`. The `v1` row stays and nothing reads it | Never sent |
| Replays (`RatingReplay`) | Provenance and real totals | Adds one | Never sent as a rating |
| Audit Events | Real, append-only | Adds one per rating | Real in the admin, shown in the export |
| Percentiles | A whole number, no rating | Rewritten by the next refresh | No change |
| Community chart releases (`CommunityRelease`) | Published numbers: `v1` ones now, shown ones after | Nothing. The rating charts are replaced at their next weekly or monthly release. The two prediction charts hold chances, not ratings, and wait for 20 new matches | A kept `v1` chart keeps its numbers and names its version. Group standing says `unavailable` until the next monthly release |
| Data exports already made | The numbers of that day | Nothing | As made. The link ends 24 hours after the file is ready, and the file is then deleted |
| Webhook events, waiting or sent | The payload as it will be sent | Adds an event for a singles or doubles rating whose sent values changed, for each linked application that listens. No old payload is rebuilt | As stored. Deleted after 30 days |
| Rating Notices | No rating | Makes none for a rating the player already has | The email reads the ratings when it is written, and gives the shown ones |
| Emails waiting to be sent (`QueuedEmail`) | The finished text, with its numbers | Nothing | As written. It is sent or given up within 3 days |
| Cached answers | Numbers as sent | Cleared for each changed rating, and gone after 5 minutes at most | The build raises the cache's `KEY_VERSION` |

`v1` history next to `v2` history is a jump in scale, not a real change. #863 can't fix that, and it must not convert `v1` numbers. The history is append-only, so a `v1` row in production would stay for good: production's database is not recreated before the pilot opens (#711). So `v2` (#881) must be live before any match counts in production. Today there is no rating there: on 2026-12-29 the public rating status showed that none was ever calculated. Players can already sign up and record matches, so only this order keeps `v1` rows out. #881 keeps the rule that no `v1` rating is compared with a `v2` one, for a recap, an email, or a webhook that spans the switch.

## The engine change it needs

| | |
| --- | --- |
| Function | `open_engine.shown_rating(rating: float) -> float`, in the public API |
| Behavior | Returns a rating of 2.5 or more unchanged, and a lower one compressed. Never below 2.0, and never puts a lower rating above a higher one. No rounding |
| Errors | `EvaluationError` for anything that is not a finite `int` or `float`. The database already refuses a rating that is not finite |
| Where it is | Merged in openpickleball/engine#250 and released in engine 1.2.0 on 2026-12-29, together with `v2` |

No other engine change is needed. The pin moved to 1.2.0 with this build. After its deploy, a full replay is needed even while `v1` stays loaded. `docs/engine.md` says how to run it by hand.

A later engine release that changes what `shown_rating` returns would move shown numbers with no replay. Treat that as a new decision with its own record.

## What #881 needs

**#881 needs #863 built and live, not only this record approved.** The two can be in one release, but `v2` must never be loaded without it:

- **The API would send ratings below 2.0,** which #881's own acceptance criteria forbid.
- **Some of it could not be taken back.** Webhooks, emails, and exports that hold a real rating below 2.0 leave OPEN.
- **The community charts would stop** at the first ranked player below 2.0.

The order is: the engine release, then the new pin and #863 with `v1` still loaded (no number changes), then `v2` and the recompute (#881). All of it comes before the pilot opens, and before any match counts in production.

## Consequences

- No response, webhook, card, email, or export holds a rating below 2.0, and players keep their real order.
- Predictions and replays are the same as without the shown rating.
- Below 2.5, a shown gap or change is smaller than the real one. A player at 1.5 can win and see 0.00. Two players shown as 2.05 and 2.15 can be far apart, and the chance to win will say so.
- "A one-point gap means about 11-4" holds for shown ratings only from 2.5 up. Text for players and partners must not promise it below that.
- The shown rating hides nothing. The formula is public, so anyone can work out the real rating. It is a way to show a number, not a privacy rule.
- Partners get the shown rating only. One that wants to calculate with ratings has to know that numbers below 2.5 are compressed, so the partner documents must say it.
- Every new place that sends a rating has to use the one module. A test calls every operation that returns a rating, for a player whose real rating is below 2.0, and fails when a new one is not covered.
- Hard rule 2 stays. The backend subtracts two shown numbers, which is formatting for display, and still computes no rating.

The build also adds "Shown Rating" to `CONTEXT.md` and updates the API descriptions, the partner documents, `docs/engine.md`, `docs/data-export.md`, `docs/peak-ratings.md`, `docs/insights/README.md`, and the rules files. The records named at the top get their "Amended by" lines then.

## Alternatives considered

- **Cut off at 2.0 when sending.** Rejected by the maintainer: players would be stuck at 2.00, and most of their gains would show as no change.
- **Keep the engine's minimum at 2.0.** Rejected in openpickleball/engine#249: it makes predictions worse.
- **Apply it in the engine's own output.** Rejected: replays, live updates, and predictions read that output, and they need the real rating.
- **Apply it in each app.** Rejected: every app and partner would need the formula, one that skipped it would show 1.4, and the webhooks and exports would still hold it.
- **Store the shown rating in a column.** Rejected: it is a second copy that can disagree with the first, it needs a migration and a rewrite of append-only rows, and it invites code to calculate with it.
- **Work it out in SQL.** Rejected: that is a copy of the formula.
- **Convert the `v1` rows to `v2`.** Rejected: ratings come only from a replay (hard rule 3), and history is append-only.
- **Send the real rating beside the shown one.** Rejected: #863 says that no response holds a rating below 2.0, and two numbers for one player would confuse people.
- **Apply it to `v1` too.** Rejected: `v1` has no rating below 2.0, and it would move every rating from 2.0 to 2.5 for no reason.
- **Send ratings at two decimals.** Not chosen: it changes every number for apps and partners, and #863 does not ask for it.
