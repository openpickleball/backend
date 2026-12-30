# Insights: what each number means

This page is for contributors. It defines every number the Insights API gives, with the least data it needs, and shows how to add one safely. Text for players is not here: it belongs to the app.

- [ADR 0153](../adr/0153-rules-for-community-stats.md) holds the rules for community charts, CS1 to CS25. If this page and the record disagree, the record is right.
- [The proposal](03-proposal.md) is the plan from before anything was built. It is a record, and parts of it have been replaced.
- [Can OPEN show a player that they improved?](05-improvement.md) tests ways to measure improvement on made-up players. None was good enough, and the maintainer has not decided yet.
- `CONTEXT.md` defines the words: Personal Insights, Season Recap, Month Recap, Event Recap, Milestone, Frequent Opponent, Upset, Rating Gap, Match Map, Group Standing, and Community Stats.

The code is in `apps/insights`. When you change a measure or a minimum, change this page in the same pull request. `apps/insights/tests/test_insights_docs.py` compares the tables here with the code.

## Operations

| Operation | Path | What it gives |
| --- | --- | --- |
| `get_my_activity` | `GET /api/v1/me/insights/activity` | Your matches on each day |
| `get_my_insights` | `GET /api/v1/me/insights/summary` | Your matches in one format, with close games, comebacks, deciding games, points, streaks, and variety |
| `get_my_season_recap` | `GET /api/v1/me/insights/recap` | One calendar year of your matches |
| `get_my_month_recap` | `GET /api/v1/me/insights/recap/month` | One calendar month of your matches |
| `get_my_event_recap` | `GET /api/v1/me/insights/recap/events/{code}` | Your matches of one event |
| `get_my_milestones` | `GET /api/v1/me/insights/milestones` | The milestones you reached, and the next ones |
| `get_my_frequent_opponents` | `GET /api/v1/me/insights/opponents` | The opponents you met most, with your record against each |
| `get_my_highlights` | `GET /api/v1/me/insights/highlights` | Your upsets, best wins, and results by rating gap in one format |
| `get_my_match_map` | `GET /api/v1/me/insights/match-map` | Your newest matches in one format, each with the other team's rating at the time |
| `get_my_group_standing` | `GET /api/v1/me/insights/group-standing` | Where your rating stands in your age group and in your division, in one official format |
| `get_prediction_results` | `GET /api/v1/insights/predictions` | How the engine's predictions turned out, in a published evaluation and in OPEN's own matches |
| `get_community_insights` | `GET /api/v1/insights/community` | Charts about OPEN as a whole |

Every operation needs a signed-in, active Account and shares the per-Account throttle. No partner can call one. Answers are sent with `Cache-Control: no-store`. The paths under `/me/` cover the Account's own Player only, and no parameter names a player. Only `get_my_frequent_opponents` and `get_my_highlights` name other players. The two under `/api/v1/insights/`, `get_prediction_results` and `get_community_insights`, give everyone the same answer.

## Words used everywhere

- **Counted match.** A match that is confirmed and not held as a possible duplicate: `Match.objects.counted()`. Pending, disputed, voided, and held matches are left out everywhere.
- **Date.** Always `played_on`, the date recorded with the match. It is never worked out from a time or converted to another time zone.
- **Demonstration.** No OPEN rating is live yet, so every rating is not final and can change. An answer that shows ratings or predictions says so in its `demonstration` field.

## Your own insights

These are plain counts of stored results and scores, worked out on request and never stored. The recaps also show your ratings from that time. The highlights show each match's chance to win and the other team's rating then. The match map shows only the other team's ratings. The group standing compares your rating with a community chart, and has a `reason` in place of the states below. Every rating sent is a shown rating, never below 2.0 ([ADR 0170](../adr/0170-shown-ratings-never-below-2.md)). The backend does no rating math. An Account with no Player gets an empty answer, not an error. Only `get_my_event_recap` differs: it gives 404 for an event with no counted match of yours.

| Part | Minimum | What it counts |
| --- | --- | --- |
| `close_games` | 5 close games | Games won by 1 or 2 points, that your team won or lost |
| `comebacks` | 5 matches with game 1 lost | Best of 3 or 5 matches your team won after losing game 1, out of all those in which it lost game 1 |
| `deciding_games` | 5 deciding games | Deciding games your team won and lost |
| `points` | 5 matches | Your team's points and the other team's |
| `streaks` | 3 matches | Your current run of wins or losses, and your longest run of wins |
| `variety` | 3 matches | How many different partners and opponents you played |
| `get_my_season_recap` | 5 matches in the year | See "Season recap" below |
| `get_my_month_recap` | 3 matches in the month | See "Month recap" below |
| `get_my_event_recap` | 2 matches in the event | See "Event recap" below |
| `get_my_milestones` | 1 match | See "Milestones" below |
| `get_my_frequent_opponents` | 3 matches against one opponent | See "Frequent opponents" below |
| `upsets` | 1 upset, for or against you | Matches won by a team with under a 40 percent chance. See "Highlights" below |
| `best_wins` | 3 wins | Your wins against the highest rated teams. See "Highlights" below |
| `rating_gaps` | 5 matches in the group | Your wins and losses by how the other team was rated next to yours. See "Highlights" below |
| `get_my_match_map` | 5 matches with stored ratings | See "Match map" below |
| `get_my_group_standing` | 50 players in the group | See "Group standing" below |

Each part has a `state`:

- `empty`: it has nothing to count.
- `sparse`: it has something, but less than its `minimum`. Show the plain counts only.
- `ready`: it has the minimum or more.

`needed` is how many more it takes to be ready, and 0 once it is. The counts are always there, except in `get_my_frequent_opponents`: its list is empty until it is ready, so there is no count to show. `share`, in close games, comebacks, deciding games, points, and rating gap groups, is the part you won, from 0 to 1. For comebacks, it is `won` out of `matches_count`. It is null unless the part is ready. For points, it is also null when no point was played, and for a rating gap group when no match in it was won or lost.

### Activity

`get_my_activity` counts matches per day, singles and doubles together. It has no minimum. Days with no match are left out. One request covers at most 366 days, both ends included. With no dates, it covers the longest range that ends on the latest date it is now anywhere on Earth.

### Summary

`get_my_insights` takes a `format`. `doubles` holds every doubles match: mixed, men's, and women's too.

- **Result.** The team that won more games won the match. When both won as many, or the match has no game, the result is `neither`.
- **Order of play.** By date. Within a day, matches with no time come first, then the rest by the time played, then by `sequence`, then by OPEN Code. This is the order the engine uses.
- **Streaks** follow that order. A `neither` match ends a run and starts none. When it is your newest match, you have no current streak.
- **Comebacks.** `matches_count` holds every best of 3 or 5 match in which your team lost game 1, whatever the result. `won` holds those whose result is a win. A game 1 with equal scores was not lost.
- **Deciding games.** A deciding game is the last game the match can have, game 3 of a best of 3 or game 5 of a best of 5, when both teams had won as many games before it. One with equal scores is not counted.
- **Best of 1** matches count in neither comebacks nor deciding games.
- **A match that ended early** follows the same rules: its result goes by the games it has, and it has no deciding game unless the last one was played. OPEN refuses such a match today.
- **Game numbers.** Games are read by `game_number`, never by the order they were stored.
- **Points and close games** include those of a `neither` match.
- **Variety.** `partners` is null for singles.

### Season recap

`get_my_season_recap` takes a `year` and covers singles and doubles together, by the date played. It gives matches, days played, the longest run of wins within the year, and close games won and lost.

- `partner` holds two numbers and never says who: `matches_together`, the doubles matches you played with your most frequent partner, and `doubles_matches`, all your doubles matches that year. It is null when you played no doubles.
- `ratings` is empty until the year is ready. Then it holds your ratings before and after the year, as shown ratings, for singles and for doubles. OPEN gives no difference between the two. `first_rated` is true when you had no rating before the year that still counts. `before` is then the first rating of the year that rests only on matches that still count, or null when that is also the last one of the year. `before` is also null when it is from another parameter set than `after`, because the two are in different units ([ADR 0178](../adr/0178-load-parameter-set-v2.md)). `first_rated` then still says whether you had a rating before the year.
- A format is left out when you were not rated in it that year, or when a stored rating it needs was removed or rests on a match that no longer counts. The docstring of `apps/ratings/year_ratings.py` has the full rule.

### Month recap

`get_my_month_recap` takes a `year` and a `month` from 1 to 12, both required. It gives the season recap's numbers for that calendar month, by the date played, with the same rules. A month with no counted match is `empty`. The month now under way is answered with what there is so far.

`ratings` follows the season's rules too, with the month in place of the year. A format is left out more often than for a year. When a match stops counting after you were rated in a later month, no new rating is stored for the earlier month. The format then stays out of that month, unless the match counts again.

### Event recap

`get_my_event_recap` takes an event's OPEN Code and covers your counted matches recorded with that event, whatever their dates. It gives the season recap's counts over those matches.

- `event` holds the event's OPEN Code and name, which your match list shows you too. It does not say who organized it.
- **Labels do not count.** A match that has only a text label for its event (`event_label`) is in no event recap.
- **No ratings.** The answer has no `ratings` field and reads no rating. Other matches played between the event's matches would be in the ratings too.
- **404.** With no counted match of yours in the event, the answer is 404, so the state is never `empty`. The 404 is the same for an event that does not exist, one you did not play in, one where your matches do not count, and an Account with no Player. The event itself is read only after a counted match is found, so nobody can use the operation to learn which events exist.

### Milestones

`get_my_milestones` covers every counted match, singles and doubles together. It takes no parameter. `reached` holds the steps you reached, and `upcoming` the next step of each kind.

| Kind | Steps | What it counts |
| --- | --- | --- |
| `matches` | 1, 10, 50, 100 | Matches |
| `win_streak` | 3, 5, 10 | Wins in a row |
| `partners` | 5, 10, 25 | Different partners |
| `opponents` | 10, 25, 50 | Different opponents |

The steps are in `MILESTONE_STEPS`, in `apps/insights/milestones.py`. Opponents have higher steps than partners because a doubles match has two.

- **Date.** `reached_on` is the date of the match that reached the step, in the order of play above. It is not the date the match was recorded.
- **Order.** `reached` is newest first. Steps that one match reached are in the order of the table.
- **When a match stops counting.** Nothing is stored, so a milestone that rested on the match goes away. If a later match still reaches the step, the date moves to that match. A match recorded late can move a date too. When a voided loss had ended a run of wins, the wins on both sides of it join, so a run can also get longer.
- **Wins in a row.** A match that is not a win ends the run. A step you reached stays after the run ends.
- **The next step.** `upcoming` is closest first, by `needed`. For `win_streak`, `count` is the run you are on now, and 0 when your newest match is not a win. For the others it is the total. A kind is left out once you reached its last step. With no counted match, `reached` and `upcoming` are both empty.
- **No names.** The answer never says who a partner or an opponent is, or which match reached a step.

### Frequent opponents

`get_my_frequent_opponents` lists the opponents you met most, with your matches, wins, and losses against each: overall, in singles, and in doubles. It takes no parameter. Only this and `get_my_highlights` name other players.

- **The numbers** are the ones `get_player_head_to_head` gives for the two of you. Both count by the same rules, in `apps/ratings/records.py`. A match you played as partners is not a meeting.
- **Doubles** holds every doubles match. The answer never says which kind, because mixed, men's, or women's doubles would tell a player's gender division.
- **Who is listed.** Opponents you met 3 times or more, singles and doubles together, and at most 10 by name. One you met less often is left out, and the answer does not say how many there are.
- **Order.** Most matches first, then the one you met last, then by OPEN Code. It never goes by wins, and there is no label such as "toughest opponent".
- **`last_met_on`** is the date of your newest match against them, in any format.
- **The state** goes by the opponent you met most. It is `ready` exactly when the list is not empty. It is `empty` with no counted match, and also when your only counted matches are 1 or 2 against hidden opponents (see below).
- **Settings.** You played in every match counted, so no setting of an opponent is read, and one aged 13 to 17 is named like an adult. Only their display name and OPEN Code are shown.

#### Hidden opponents

An opponent whose Account is inactive or deleted is hidden: no name and no code (ADR 0078, ADR 0139). The answer must not let you tell one hidden player from another.

- All of them are one item with a null `code`, named "Deleted player" when every one of those Accounts was deleted, else "Inactive player".
- The item adds up every hidden opponent, however few matches each had. The minimum of 3 is for the total. If it were used on each of them, an item of 3 matches would mean one player with 3.
- A doubles match with two hidden opponents counts once.
- `last_met_on` is null, because a date would point at one match.
- The item is always last and does not take one of the 10 places, so its place says nothing.
- While the item is not listed, its matches do not count toward `needed`: no new match can name a player while their Account is inactive.

### Highlights

`get_my_highlights` takes a `format` and covers all your counted matches in it, with no dates. It shows what the engine stored for each match (`ratings.MatchUpdate`, [ADR 0162](../adr/0162-store-what-the-engine-reports-for-each-match.md)). The backend works out no chance and no rating. It only takes 1 minus a chance for the other team, the plain mean of two partners' ratings, the difference between two teams, and the share of matches won.

- **Upsets.** A match won by a team with under a 40 percent chance. `won` holds those your team won, and `lost` those it lost. Exactly 40 percent is not an upset, and neither is a match with the result `neither`. The newest 10 each way are listed. The counts hold them all.
- **Best wins.** Your 5 wins against the teams with the highest `opponent_rating`. For equal ratings, the newest comes first. The list is empty until you have 3 wins.
- **Rating gaps.** Five fixed groups by the other team's rating minus your team's, both just before the match. It uses the stored ratings, whose mean is what the engine compares, not the shown ones. Shown ratings below 2.5 are closer together, so a match can be in a group with a wider gap than the numbers you see. All five are always in the answer.
- **`win_chance`** is your own team's, from 0 to 1. The engine gives none for a few matches. Such a match is not looked at for upsets, and `matches_left_out` inside `upsets` counts it. The other two parts still use it.
- **`opponent_rating`** is the other team's shown rating just before the match, in doubles the plain mean of its two players'. It always comes with `opponent_reliability`. The reliability is from just after the match, because the one before it is not stored.
- **Values can change.** Every replay rates every match again. A value from a live update is marked `provisional` until the next replay, and so is a rating gap group that holds one.
- **Before the first replay**, only matches a live update has rated have stored values. The others are only counted, in `matches_left_out`.
- **Doubles** uses the overall doubles values for every doubles match. The answer never says which kind of doubles it was, because that would tell a player's gender division.
- **Names.** `opponents` holds the display name and OPEN Code of the players on the other team, as your match list does. A partner is not named.

The groups:

| Group | The other team's rating minus yours |
| --- | --- |
| `much_lower` | -0.7 or lower |
| `lower` | Above -0.7, up to and including -0.25 |
| `even` | Above -0.25 and under 0.25 |
| `higher` | From 0.25, under 0.7 |
| `much_higher` | 0.7 or more |

The steps are small because a small gap already matters. With the engine settings OPEN uses, in a side-out game to 11, a team rated 0.25 lower wins about 38 percent of the time, one rated 0.7 lower about 19 percent, and one rated 1.14 lower about 6 percent. So `even` is close to a coin toss, and a win in `higher` is about where upsets begin. With wider steps, most matches would fall into one group. The groups are the same for both teams: your `higher` match is in `lower` for the other team. They only sort matches, and no chance is worked out from them. The steps are in the units of parameter set `v2`. They were 0.1 and 0.3 under `v1`, and mean about the same ([ADR 0178](../adr/0178-load-parameter-set-v2.md)).

**Hidden players.** A match with a partner or an opponent whose Account is inactive or deleted is in no list, count, or group. The stored values would let you work out a rating you may not look up. `matches_left_out` counts it together with the matches that have no stored values, and never says which is which.

The rows are read in `apps/ratings/own_matches.py`, which applies the rules about hidden players and doubles for every insight and for `get_player_performance`. Build on it, never on `MatchUpdate` itself, when an insight needs the stored values of a player's own matches. The match page's explanation of a rating change uses the same module. Two reads are apart from it. Peak ratings have their own, `apps/ratings/peaks.py`, because they also count matches with a hidden player, once the player's reliability is 60 or more. `apps/ratings/match_changes.py` reads the player's own rating change for each match of a page, also when a player in it is hidden, and never gives it to anyone else (ADR 0166).

### Match map

`get_my_match_map` is for a chart with a dot for each match: when it was played, how the other team was rated at the time, and whether you won. It takes a `format`. It shows the rating from just before the match (`ratings.MatchUpdate`), never a current one. The backend's only arithmetic is the plain mean, in doubles, of the two opponents' ratings, and of their reliabilities.

- **`opponent_rating`** is the other team's shown rating, just before the match. In doubles it is the plain mean of its two players'.
- **`opponent_reliability`** always comes with it. It is from just after the match, because the one before it is not stored.
- **Your own ratings are not in it.** Those around a left-out match would give back directly what it changed. In singles they can still be worked out from `opponent_rating` and `get_player_performance`, so this is less data shown, not a full protection. A chart takes its line from `list_player_rating_history`. Its rows are dated by when they were recorded (`recorded_at`), not by the date played.
- **What is listed.** The newest 200 matches with stored ratings, in the order of play, oldest first. There are no pages, because the chart is one picture and `list_my_matches` has every match. The list is empty until you have 5.
- **The counts are over every match, not the listed ones.** `matches_compared` holds all matches with stored ratings, and the state goes by it. `older_matches_count` says how many of them are older than the ones listed. It is 0 until the state is `ready`.
- **`matches_left_out`** counts the matches with no stored values together with those that have a hidden player, and never says which is which. The rule is the one for [Highlights](#highlights).
- **Values can change.** A match rated by a live update is marked `provisional` until the next replay. Before the first replay, the others are only in `matches_left_out`.
- **Doubles** uses the overall doubles values for every doubles match, and the answer never says which kind it was.
- **No names.** The answer does not say who else played. The match opens by its `code`.

### Group standing

`get_my_group_standing` takes a `rating_format`, `singles` or `doubles`. It compares your current shown rating with your group in the last monthly charts `ratings_by_age` and `ratings_by_division`, each on its own. [ADR 0168](../adr/0168-where-a-player-stands-in-their-group.md) has the rule and the reasons for it.

| `standing` | When |
| --- | --- |
| `top_25` | Your rating is at least 0.05 above the top of the group's middle half |
| `top_50` | Otherwise, it is at least 0.05 above the group's median |
| `middle_or_below` | Otherwise |

- **It counts nobody.** It reads the published charts and your own rows, never another player's. So it tells nothing about others that the chart does not, and between releases it moves only with your own rating, settings, or age, an engine upgrade, or a withdrawn chart.
- **The 0.05** covers the rounding of the chart's numbers, so the answer never claims too much. It can claim less.
- **Who gets one.** A player who counts by the chart's own rules now, in a group whose size range starts at 50 or more, when the rating and the chart have the same engine and parameter versions. Your age group goes by your age on January 1 of the chart's year.
- **`reason`** says why there is no standing. The first that fits is given: `under_18`, `not_in_rankings`, `detail_hidden`, `not_established`, `provisional`, `not_enough_players`, or `unavailable`. None says how close a group is to 50.
- **Only you see it.** It is not stored, and it is not on your profile, in your data export, or in a partner's answer.

## Prediction results

`get_prediction_results` gives a fixed table, copied by hand from a public evaluation report into `apps/insights/published_predictions.py`. Each group holds the matches the engine gave a similar chance: the mean chance, how often it came true, the 95% range of that rate, and the number of matches. The backend calculates nothing here.

This table is not about OPEN's matches or about the player who asks. It covers doubles at one club, with engine settings that were tuned for that test. They are not the ones OPEN uses: they were not parameter set `v1`, and they are not `v2`. No evaluation of `v2` is published yet. The answer carries these limits in `limits`. A group with fewer than 20 matches is marked `small`, because its win rate says little.

The [report](https://github.com/openpickleball/evaluation/blob/27c4916f2eaa916f274418b69de5faf6b94db70a/reports/initial-2026-11/technical-report.md#2-calibration) and the [method](https://github.com/openpickleball/evaluation/blob/27c4916f2eaa916f274418b69de5faf6b94db70a/writeup.md) are linked at the commit the table was copied from.

### In OPEN's own matches

The same operation gives two charts from OPEN's own matches, in `live_predictions` and `upset_rate`. They have a release of their own ([When charts are made](#when-charts-are-made)). [ADR 0164](../adr/0164-live-prediction-results.md) says what they count and why.

| Chart | Minimum | What it counts | Period | Groups | A group that is too small |
| --- | --- | --- | --- | --- | --- |
| `live_predictions` | 200 predicted matches | How often the engine's chances came true, for one team in each match, picked without looking at the result | Every match that counted at the release, up to the last full replay before it | Ten, by that team's chance | Shows "fewer than 20" and no rates |
| `upset_rate` | 200 predicted matches | How often the team with the lower chance won. Even matches are left out | Every match that counted at the release, up to the last full replay before it | Five, by the lower chance, up to 50 percent | Shows "fewer than 20" and no rates |

- **Each chance comes from the newest full replay**, which works it out from the matches before that match. So it can differ from what OPEN showed on the day.
- **A chart is null** when no release has it, and `sparse` under its minimum.
- **A chart can be some weeks old.** It is made again only after at least 20 more matches. A match voided since can still be in it. Show `released_on`.
- **`matches` is a lower bound**, worked out from the groups that show. Do not add the groups up.
- **Keep them apart from the evaluation.** The engine settings differ, so their numbers are not one result.
- **They can still give a little away.** In rare cases the size and results of a small group follow. And someone who knows every other new match can tell about what chance the engine gave one match, from two releases. ADR 0164 lists the accepted cases.

## Community charts

`get_community_insights` gives the last release of each chart below, in this order.

| Chart | Minimum | What it counts | Period | Groups | A group that is too small |
| --- | --- | --- | --- | --- | --- |
| `rating_spread` | 50 players in the format | Players by rating, once for singles and once for doubles | Ratings on the release day | Bands of 0.5, from 2.0 to 8.0 | Merges with a neighbor |
| `ratings_by_age` | None for the whole chart, only for its groups | Players by age, with the median rating and the middle half, once for singles and once for doubles | Ratings on the release day, and the age on January 1 of that year | 18 to 29, then ten years each, up to 70 and over | Merges with a neighbor |
| `ratings_by_division` | None for the whole chart, only for its groups | Players by gender division, with the same statistics, once for singles and once for doubles | Ratings on the release day | Men's and women's divisions | The chart is withheld |
| `matches_by_month` | 10 matches | Counted matches | 12 calendar months, up to the month of the release (UTC) | Months | Shows "fewer than 10" |
| `matches_by_weekday` | 100 matches | Counted matches | Every match so far | Monday to Sunday | Shows "fewer than 10" |
| `matches_by_format` | 100 matches | Counted matches | Every match so far | Singles and doubles | Shows "fewer than 10" |

The charts by age and by division have no minimum of their own. A group needs 25 players to appear, and stays while it has 20 and the last release had it. The age chart then needs three groups, and the division chart both.

The match charts count singles and doubles together. For months, only the matches in those 12 months count toward the minimum. The last month was not over at the release, so its number is only so far.

### Rules ready, not served yet

`apps/insights/disclosure.py` already has a function for this chart, but nothing calls it and the API does not give the chart. When it is served, move its row to the table above, and its entry in `MEASURES` in `test_insights_docs.py` with it.

| Chart | Minimum | Issue |
| --- | --- | --- |
| `matches_by_hour` | 200 matches with a start time | [#739](https://github.com/openpickleball/backend/issues/739) |

The API does not give a chart of players by state either. [#734](https://github.com/openpickleball/backend/issues/734) has an open decision about it: do not serve it until that is settled.

### How OPEN protects players

A chart must never help someone learn a detail that a player chose to hide. ADR 0153 has the exact rules. In short:

- **Who is counted.** A chart about players counts only those a percentile counts: they show in rankings, and their rating is established and not provisional. A chart by age, division, or state also needs the player to show that detail. No chart about players counts anyone under 18. A chart about matches counts every counted match and says nothing about who played.
- **Opting out.** A player who leaves rankings is gone from every chart about players at the next release. One who hides their age, division, or place is gone from the chart by that detail. Match charts still count their matches.
- **Minimums.** A chart shows only when it has enough players or matches, and a group only when it is large enough.
- **Rounding.** Counts are rounded down to the nearest 10. A chart by age, division, or state gives a size range, such as "20 to 49", and never a count. A rating statistic is the shown rating of one player in the group, picked by its position and never averaged, then rounded to 0.1.
- **Merging.** A rating or age band that is too small joins its neighbor.
- **A second hidden group.** Other groups of players that are too small are hidden. Then the smallest group that would have shown is hidden too, so the first cannot be found by subtraction. The division chart has only two groups, so it shows both or neither.
- **At least three groups.** A chart about players with fewer is withheld. The division chart is the exception.
- **Sparse.** A withheld chart has the status `sparse` and never says which group was too small. The rating spread and the match charts can also give `progress`, a rounded count toward the minimum. Once the minimum is met there is no `progress`, even if the chart is still withheld. A chart by age or division never gives any.
- **Matches need less.** Match charts hide no group and may have fewer than three, because a match count names nobody.

**Raw counts never leave the task.** The release task counts in memory and passes the counts to `disclosure.py`. Only what that module returns is kept. An exact count would show when one person joins or leaves, and none of the rules above would protect it in a log, a task result, a table, or a backup. So raw counts are never logged, stored, returned, or put in a task's arguments.

### When charts are made

- `apps.insights.tasks.release_weekly_charts` runs every day at 05:05 UTC. The first run of a week, which starts on Monday in UTC, makes the release. Later runs that week do nothing, so a failed Monday is repeated on Tuesday.
- The same daily run then releases the two prediction charts, `live_predictions` and `upset_rate`, at most once a week, and only when at least 20 matches of both are new. New means recorded on a later UTC day than their last release, and not recorded again: a correction does not count, and neither does a match whose same players had one on the same day recorded by then. With fewer, the last release stays as it is, and the next day's run looks again. A new engine version, a voided match, or a deleted Account never causes one ([ADR 0164](../adr/0164-live-prediction-results.md)).
- `apps.insights.tasks.release_monthly_charts` runs every day at 05:20 UTC and does the same for a calendar month in UTC. It makes the charts by age and by division.
- Charts are never live. A week or a month that has a release never gets a second one. If one chart fails, the whole release of that cadence waits and the last one stays. The weekly charts and the prediction charts are tried apart, so an error in one leaves the other, and the task fails when either does.
- Only the latest release is kept: one `CommunityRelease` row for the weekly charts, one for the monthly ones, and one for the prediction charts. The two operations under `/api/v1/insights/` read the stored releases, never a match, a player, or a rating. The [group standing](#group-standing) reads the monthly one and the player's own rating.
- A wrong or unsafe chart is withdrawn with `withdraw_community_chart` ([runbook](../runbook.md#a-community-chart-is-wrong-or-unsafe)). It is then missing from the answer, not `sparse`, until its next release. A withdrawn prediction chart is null instead, and comes back only after 20 new matches.

### Reading the rating spread

- **Players who just played can be missing.** A match makes a rating provisional until the next full replay, and provisional ratings are not counted.
- **The replay and the release are not tied together.** The scheduled replay runs once the last replay is 7 days old, on whatever weekday that is. The release is on Monday. After a replay on a Thursday, players who play that weekend are missing on Monday, unless something else causes a replay first. If many players turn out to be missing, tying the two together is the fix.
- **Bands change.** Merged bands can be wider than 0.5, and can differ from one week to the next. Read `rating_from` and `rating_to`, never a fixed list.

### Reading the ratings by age and by division

- **Players who just played can be missing**, as in the rating spread.
- **Age is the age on January 1** of the release's year. A birthday moves nobody during the year, and every January the bands move by one birth year. A player who turns 18 can first be counted in the age chart from the year after, and in the division chart from the next release. Neither happens by itself: a player who joined at 13 to 17 starts with rankings, age, and division private, and is counted only once they turn on rankings and that detail.
- **The division chart has a note**: players who hide their division are left out. It is fixed text, so it does not say that anyone does. Show it with the chart.
- **A difference is not a cause.** A higher median in one group does not say that age or division makes anyone play better. The players who are counted chose to show that detail.

### What the charts can still tell someone

The rules lower the risk. They do not remove it. Someone who already knows most of a small group can learn a little about the rest. Someone who compares two releases, two charts, or a chart with OPEN's other stats and rankings can sometimes narrow down a number that one chart hides, and in rare cases work it out exactly. ADR 0153 lists each case under "Consequences" and says why it is accepted, and ADR 0164 lists those of the prediction charts. Anything beyond these lists is a security bug: report it privately, as the [security policy](https://github.com/openpickleball/.github/blob/main/SECURITY.md) says.

## Limits

Other limits, by the name of the constant in the code.

| Constant | Value | What it limits |
| --- | --- | --- |
| `MINIMUM_COUNT` | 10 | Players or matches behind a count |
| `MINIMUM_PREDICTED` | 20 | Matches in a group of predicted matches |
| `NEW_PREDICTED_MATCHES` | 20 | New matches before the prediction charts are made again |
| `APPEARS_AT` | 25 | Players a group by age, division, or state needs to appear |
| `STAYS_AT` | 20 | Players such a group needs to stay |
| `MINIMUM_GROUPS` | 3 | Groups in a chart about players, the division chart apart |
| `MINIMUM_AGE` | 18 | Age of a player counted by age, division, or state |
| `ROUNDING` | 10 | Counts are rounded down to a multiple of this |
| `CLOSE_GAME_MARGIN` | 2 | Points a close game is won by, at most |
| `ACTIVITY_MAX_DAYS` | 366 | Days in one activity request, and in one `get_player_performance` request |
| `FREQUENT_OPPONENTS_LIMIT` | 10 | Opponents listed by name, the merged hidden ones apart |
| `UPSETS_LIMIT` | 10 | Upsets listed each way, for and against you |
| `BEST_WINS_LIMIT` | 5 | Best wins listed |
| `MATCH_MAP_LIMIT` | 200 | Matches listed in the match map, the newest ones |
| `SMALL_GROUP_MATCHES` | 20 | A prediction group with fewer is marked `small` |
| `PERCENTILE_MINIMUM_POPULATION` | 20 | Players in a format before it has percentiles |

## Related numbers from other operations

The app can show these beside Insights, but they are not in `apps/insights`:

- **Percentile**, in `get_player_ratings`: the share of the other counted players with a lower rating. It counts the same players as the rating spread, and is refreshed every 15 minutes.
- **Rating history**, in `list_player_rating_history`.
- **Stats by format**, in `get_player_stats`.
- **Peak ratings**, in `get_player_peak_ratings`: the highest rating in each format in the last 12 months, and ever, from matches that left you with a reliability of 60 or more ([guidance](../peak-ratings.md)).
- **Results against what the rating predicted**, in `get_player_performance`: for the player only, the share of points the engine expected in each match, the share it rated their team on, and from 5 matches the mean difference ([ADR 0162](../adr/0162-store-what-the-engine-reports-for-each-match.md)).
- **Partner results**, in `list_player_partner_stats`: `versus_expected` on each partner, for the player only. It is the same mean difference over the doubles matches the two played together, from 5 compared matches. It describes the team, not the partner. The list is ordered by matches played, never by this value. A match with an inactive opponent, or with no stored values, is not compared. It still counts in the record, and in `matches_left_out`, which never says why. Inactive and deleted partners stay merged in one item, where it is null.

## Add a personal insight

1. **Count it** in `apps/insights/personal.py`, or in its own module there, as `recap.py`, `milestones.py`, `opponents.py`, `highlights.py`, and `match_map.py` do. Take the signed-in Account and read only its own Player. Start from `own_matches()`, or from `Match.objects.counted()`. For the chances and ratings the engine stored, start from `own_stored_matches()` in `apps/ratings/own_matches.py`. Use a fixed number of queries, however many matches there are. If it needs rating math, the change belongs in the engine.
2. **Give it a minimum** and pass the count to `Shown.of()`, so it has the same states as the others. Add the minimum to the table above, and to `MEASURES` in `apps/insights/tests/test_insights_docs.py`. Any other limit goes in "Limits" and in `OTHER_LIMITS`.
3. **Add the schema** in `apps/insights/schemas.py`, with a description on every field. Send a rating as its shown rating, from `apps/ratings/shown.py`.
4. **Add it to an operation** in `apps/insights/api.py`. A new one goes on `me_router`, which brings the sign-in and the throttle. Give it an `operation_id` and `@decorate_view(never_cache)`. No parameter may name a player. Do not name anyone else unless the insight is about them. If it is, follow [Hidden opponents](#hidden-opponents): show only a display name and an OPEN Code, and merge every player whose Account is inactive into one item that says nothing about any one of them. An insight that shows a stored chance or rating of a match leaves the whole match out instead, as [Highlights](#highlights) and the [match map](#match-map) do.
5. **Test it** in `apps/insights/tests`: under, at, and with none of the minimum, an Account with no Player, another player's match, pending, held, and voided matches, and that the queries do not grow with the matches. Then run the whole suite: see [When a test fails](#when-a-test-fails).
6. **Regenerate the API document** with `uv run python manage.py export_openapi_schema`.
7. **Update the docs**: this page, `.claude/rules/api.md`, `.claude/rules/current-status.md`, Personal Insights in `CONTEXT.md`, and the `insights` tag in `config/api_docs.py`. A new operation also goes in "Operations" above, and in the docstrings of `apps/insights/api.py` and `config/api.py`. In `docs/privacy/personal-data-inventory.md`, update the row of every field the insight reads, such as those of `matches.Match`: it says where the value is shown, and no test notices when it is out of date. Say in the pull request whether the Privacy Policy already covers it.

## Add a community chart

1. **Check ADR 0153.** If it does not cover the chart, write a new record first.
2. **Publish it through `apps/insights/disclosure.py`**, the only module that may merge, hide, round, or withhold. Use the function that is there, or add one with its own `CommunityChart` name and a fixed list of groups. Change `METHODS_VERSION` with any change to what the module publishes.
3. **Read the rows** in `apps/insights/community.py`. `match_charts()`, `rating_spreads()`, `rating_details()`, and `prediction_charts()` are the examples. Players come from `percentile_population()`, matches from `Match.objects.counted()`. Read charts that can be compared in one query. Count in memory, pass the counts, and any rating as its shown rating, straight to `disclosure.py`, and return its `Disclosure`. Log nothing.
   - A chart by age, division, or state also passes each player's own settings. Pass every player of the population, and let `disclosure.py` leave out the ones who hide the detail.
   - A chart that shows ratings or chances must carry the one `EngineVersion` of what it read. `_one_version()` gives it: it raises when there are two, and uses the newest replay's version when there is no rating to read.
4. **Release it.** Add a weekly chart to `weekly_charts()`. A chart by age, division, or state is monthly: add it to `monthly_charts()`. Its build must also pass the last monthly release's `large_enough` for the same chart and format as `previous`, or an empty list when there is none. `rating_details()` shows how. `prediction_charts()` has a release and a rule of its own: a chart of predicted matches belongs there, since any other release of the same matches would get around the rule.
5. **Serve it.** Add the name to `ServedChart` in `apps/insights/schemas.py`, and update the docstring of `get_community_insights`. The answer has a count, a size, a median, and a middle half, so a chart with a percentage also needs a new field in `CommunityGroupOut` and in `_stored_charts()`. The privacy checks fail when a published value is missing from the answer. A prediction chart goes in `SERVED_PREDICTION_CHARTS` instead, with its field in `PredictionResultsOut` and `StoredPredictionsOut`, its method in `PREDICTION_METHODS`, and the docstring of `get_prediction_results`. When the answer's shape changes, raise `KEY_VERSION` in `apps/ratings/cache.py`.
6. **Test it.**
   - `test_disclosure.py`: a test for each rule that applies, named `test_csNN_...` for its rule.
   - `test_disclosure_hidden_counts.py`: add every chart about players to the search for a hidden count.
   - `community_privacy.py`: add a row to `CHARTS`, with limits taken from the ADR and never from `disclosure.py`. The made-up community must be large enough for the chart to show.
   - `test_community_privacy.py`: `add_state_chart()` adds a stand-in for the state chart, which no release builds. Remove it once the real chart is released: a stand-in can hide the real chart from the checks, and no test notices. Leave its helper `detail_charts()` in `community_data.py` as it is: another test uses it.
   - No privacy check can see that `previous` came from the wrong format or cadence. `test_community_rating_details.py` tests that for the charts by age and division: do the same for a new one.
   - `test_insights_docs.py`: a served chart goes under "Community charts" in `MEASURES`, if it has a minimum. Any other new limit goes in `OTHER_LIMITS`.
   - Then run the whole suite: see [When a test fails](#when-a-test-fails).
7. **Add seed data** in `apps/devdata/insights.py`, so the `full` level shows the chart. The seed makes all three releases.
8. **Regenerate the API document** with `uv run python manage.py export_openapi_schema`.
9. **Update the docs**: this page, the list of built charts in ADR 0153, `.claude/rules/insights.md`, `.claude/rules/api.md`, `.claude/rules/current-status.md`, Community Stats in `CONTEXT.md`, the `insights` tag in `config/api_docs.py`, the docstrings that describe the charts in `apps/insights/api.py` and `config/api.py`, and `docs/privacy/personal-data-inventory.md`. There, update "Community stats", `insights.CommunityRelease`, and the row of every field the chart reads, the privacy settings included: no test notices when one is out of date. For a chart about players, also update `.claude/rules/ratings.md` and the description of each setting that leaves the chart, in `apps/players/schemas.py`.
10. **Check the Privacy Policy.** It must describe the chart before the chart goes live.

`withdraw_community_chart` takes every `CommunityChart` name, so it needs no change.

## When a test fails

The lists above name the main tests and the places we know no test checks. Run the whole suite to find others.

- **A test that pins a version, a list of charts, or how releases are stored.** Update it. Examples are `KEY_VERSION`, `METHODS_VERSION`, the charts of a release, and the seed.
- **A case in `test_community_privacy.py` that breaks a rule on purpose, in the stand-in from `add_state_chart()`.** Once the real chart replaces the stand-in, make the case break the same rule in the real chart.
- **A rule test or a privacy check.** Fix the chart. Never loosen what a check requires.

## How the engine works

The backend shows what the engine gives and never works out a rating. These pages are for the engine version OPEN pins, 1.2.0:

- [What a rating means](https://github.com/openpickleball/engine/blob/v1.2.0/docs/model.md#what-a-rating-means)
- [The shown rating](https://github.com/openpickleball/engine/blob/v1.2.0/docs/model.md#the-shown-rating)
- [Reliability](https://github.com/openpickleball/engine/blob/v1.2.0/docs/model.md#reliability)
- [Win probability](https://github.com/openpickleball/engine/blob/v1.2.0/docs/model.md#win-probability)
- [Evaluation and calibration](https://github.com/openpickleball/engine/blob/v1.2.0/docs/model.md#evaluation-and-calibration)
- [Established](https://github.com/openpickleball/engine/blob/v1.2.0/docs/behavior.md#established) and [provisional](https://github.com/openpickleball/engine/blob/v1.2.0/docs/behavior.md#provisional-and-authoritative-ratings) ratings
- [Parameter sets and their versions](https://github.com/openpickleball/engine/blob/v1.2.0/docs/parameters.md)
