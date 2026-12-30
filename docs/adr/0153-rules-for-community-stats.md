# 0153. Rules for community stats

- Status: Accepted
- Date: 2026-12-21
- Amends: [ADR 0009](0009-personal-data.md) (a new purpose for the birth year and month, gender division, and region), [ADR 0074](0074-player-rankings.md) (decision 7 rejected a count of ranked players), [ADR 0077](0077-leaving-rankings.md) (the ranking settings also decide who community stats count), [ADR 0080](0080-profile-age-group-and-gender-division.md) (the age group and gender division settings also decide who a community chart by age or division counts), [ADR 0109](0109-rating-percentiles.md) (the percentile population is counted in more places, and a rounded count of it is shown), and [ADR 0132](0132-a-players-age-and-what-partners-see.md) (an age may be used in a list of groups, never in a list of players)
- Amended by: [ADR 0164](0164-live-prediction-results.md) (#735: what the live predictions and the upset rate count, their own release, made again only after 20 more matches, and the accepted cases of what they can still give away)
- Amended by: [ADR 0168](0168-where-a-player-stands-in-their-group.md) (#738: CS24, the backend may compare a player's own rating with the published ratings by age and by division, for that player only)
- Amended by: [ADR 0170](0170-shown-ratings-never-below-2.md) (#863: each rating sent is the shown one, never below 2.0)

This answers issue #720. It is part of the Insights epic (#719). The match charts by month, weekday, and format (#722), the rating spread (#723), the ratings by age and by division (#733), and the live predictions and the upset rate (#735) are built. The charts by state and by time of day are not.

## Context

Community stats are charts about OPEN as a whole: how ratings are spread, how many matches are played, and later how ratings vary by age or division and which states have players. Any signed-in player can see them.

Signed-in players can already look up each other's ratings. What they cannot always see is an age, a gender division, or a place. A chart must never help someone learn a detail that a player chose to hide.

The maintainer approved the [Insights plan](../insights/03-proposal.md) on 2026-12-20. Its privacy section decided the main points: existing settings are the opt-out, the minimum sizes, the rounding, the hiding, and the schedule. This record turns them into numbered rules, so that code and tests can name each one. The plan left some points open, and in a few places it disagrees with the issues made from it. "Settled here" lists what this record chose for those.

Publishing how the protection works is safe. It depends on the sizes of the groups, not on the rules being secret (#579).

## Decision

Two kinds of chart:

- A **player chart** counts players. A player chart that groups them by age, gender division, or state is a **detail chart**. The rating spread is a player chart but not a detail chart.
- A **match chart** counts matches: matches by month, by weekday, and by format, the upset rate, live predictions, and time of day.

The published predictions table (#724) is neither. It is copied from a public evaluation report and counts no OPEN player or match, so only CS23 to CS25 apply to it.

The size rules run in this order: CS14 merges, using the limits CS10 and CS12 set, then those two decide which groups are large enough, CS15 hides one more, then CS11 and CS16 decide whether the chart shows.

A test for a rule names its number, for example `test_cs12_...`. A number is never reused. A rule changes only through a new record.

### Who is counted

**CS1. Rankings.** A player chart counts only the players a percentile counts in that format: `percentile_population()` (ADR 0109). So the player shows in rankings (`ranking_visibility`), has an active Account, has a birth year and month, and has an established rating that is not provisional. A player who leaves rankings leaves every player chart.

**CS2. The detail's own setting.** A detail chart counts a player only while the player also shows that detail to signed-in players:

| Chart by | Settings that must be on, besides rankings |
| --- | --- |
| Age | `age_group_visibility` |
| Gender division | `gender_division_visibility` |
| State | `city_region_visibility` and `area_ranking_visibility` |

A hidden detail is never counted, not even without a name. The retired `division_ranking_visibility` is not read.

**CS3. Nobody under 18.** No player chart counts a player under 18. In the rating spread, the ranking setting does this: it starts off before 18 and cannot be turned on until 18 (ADR 0097). A detail chart also checks the age itself. The age chart uses CS7's age, so a player first counts in it in the year after they turn 18. The division and state charts use the player's age on the day of the release, by the end-of-month rule, the same age that opens the ranking setting. In those two charts the check reads the age of a player who hides it, only as a second guard. It leaves out nobody whom the ranking setting lets in, so it cannot reveal a hidden age.

**CS4. Match charts count every counted match.** That is `Match.objects.counted()`: confirmed, and not held as a possible duplicate. It includes matches played by players under 18 and by players who left rankings, as the public network stats do (ADR 0143). A match chart says nothing about who played. Charts by format use `Match.format`, singles or doubles, never a category format, which names a division.

**CS5. Opting out.** A changed setting, a deleted Account, or a removed detail takes effect at the chart's next release (CS21), so within a week or a month unless a run fails. There is no separate setting for community stats. Opting out never hides a chart from the player.

### Groups

**CS6. Fixed tables.** The only choice a viewer has is singles or doubles. It changes the player charts. Match charts always cover singles and doubles together. There are no filters. A player chart covers official ratings only, never a category stat, which names a division (ADR 0103). No chart is by city, metro area, or club. No chart combines two details. Nothing is guessed from a name, a picture, or where someone plays.

**CS7. Age bands.** 18 to 29, 30 to 39, 40 to 49, 50 to 59, 60 to 69, and 70 and over. The age is the player's age on January 1 of the release's year, so a birthday never moves anyone between bands during the year. By the end-of-month rule (ADR 0009) that is the release year, minus the birth year, minus 1. The birth month is not needed. Five-year bands need a new record, and at least 100 players in every band.

**CS8. Division and state.** The divisions are the men's division and the women's division, and the chart says that players who hide theirs are left out. The states are the 50 US states and the District of Columbia, matched from the stored region. A region that matches none is left out and never logged. A state shows how many players, never their ratings, because groups that have not played each other cannot be compared.

**CS9. Rating bands.** 0.5 wide, from 2.0 to 8.0. A band holds its lower end, and the last band also holds 8.0. A merged band is labeled with the ends of the bands in it, so the first and last bands always reach 2.0 and 8.0.

### Sizes and rounding

**CS10. Minimum group size.** A group shows a count only with at least 10 players or matches. A group in a detail chart, and any rating statistic or percentage about people, needs at least 20 players. A group of predicted matches needs at least 20 matches.

**CS11. Minimum chart size.** A chart is withheld until it has:

| Chart | Minimum |
| --- | --- |
| Rating spread | 50 players in the format |
| Matches by month | 10 matches |
| Matches by weekday, matches by format | 100 matches |
| Upset rate, live predictions | 200 predicted matches |
| Time of day | 200 matches with a start time |

The matches are counted over singles and doubles together, and predicted matches within one engine and parameter version. Results of two versions are never mixed (#735).

A detail chart has no minimum of its own beyond CS10 and CS16.

**CS12. Appear at 25, disappear under 20.** A group that needs 20 players appears once it has 25. It stays until it has fewer than 20, unless CS14 merges it with a neighbor or splits it. So one person cannot move it back and forth across the limit. It is the same group only if the chart's last release had one with exactly the same ends or name. Otherwise it needs 25. A group that CS15 hid counts as one the last release had, because it was large enough. So does a group that was large enough in a chart that was withheld. Rating bands need only 10 players and have no such gap.

**CS13. Rounding.** A count is rounded down to the nearest 10. A detail chart never gives a count, only one of these sizes: 20 to 49, 50 to 99, 100 to 249, 250 to 499, 500 to 999, or 1,000 or more. A rating statistic is a median and a middle half (the 25th and 75th percentiles). Each is a stored rating, picked and never averaged: with the group's ratings in order, lowest first, it is the one at position 25, 50, or 75 percent of the group size, rounded up to a whole position. It is then rounded to 0.1, with a half rounded up. In a group of 25, those are the 7th, 13th, and 19th ratings. A percentage is a whole number, with a half rounded up. CS19's limits apply after that.

**CS14. Merge first.** Age bands and rating bands that are too small merge with a neighbor before anything is hidden. Start at the lowest band. A band is too small when it is under the limit for a group with exactly its ends: 10 for a rating band, and for an age band 25, or 20 if the chart's last release had that group. A band that is too small joins the next one up, until the group is large enough. If the last one is still too small, it joins the group below it, until it is large enough. An empty band merges like any other. No other kind of group merges.

**CS15. Hide a second group.** When a player chart hides a group, it also hides the smallest group that would have shown. If two are equally small, the one that comes first in the chart's fixed order is hidden. States are in alphabetical order. An empty group is a hidden group: a state with no players looks the same in the chart as a state with 19.

**CS16. At least three groups.** A player chart with fewer than three groups left is withheld. The division chart is the exception, because it has only two: it shows when both are large enough and is withheld otherwise, and CS15 does not apply to it.

**CS17. A withheld chart says only that it is sparse.** It never says which group was too small. The rating spread and the match charts may also say how far along they are to CS11's minimum: the count so far, rounded down to the nearest 10. Under 10, zero included, they say only "fewer than 10". Once the minimum is met they give no number, even if the chart is still withheld. That shows that the minimum is met, and for the rating spread that fewer than three groups are left after CS14. A detail chart never shows progress.

**CS18. No totals.** Apart from CS17's progress, a player chart never gives its total or says that a group is missing. A division chart's note (CS8) is fixed text, shown whether or not anyone hides theirs.

**CS19. No extremes.** A percentage about people stops at "under 10%" and "over 90%" in a group of 20 to 40, and at "under 5%" and "over 95%" in a larger one. The rating spread shows rounded counts and no percentages. The highest and lowest ratings are never shown as such.

**CS20. Match charts hide less.** CS15 and CS16 protect people, so they do not apply to match charts. A month, weekday, format, or hour with fewer than 10 matches, zero included, shows as "fewer than 10". A group of fewer than 20 predicted matches shows as "fewer than 20", with no result.

### Releases

**CS21. Weekly and monthly.** The rating spread and the match charts are released once a week, and detail charts once a month, never live. A run that failed may be repeated, but a period that already has a release never gets another. A changed setting never causes one. The live predictions and the upset rate have a release of their own, at most once a week and only after at least 20 more matches ([ADR 0164](0164-live-prediction-results.md)). A release found to be wrong or unsafe is withdrawn: its chart is left out of the answer until the next period (for those two, until their next release), not shown as sparse, and its groups start again at 25 (CS12).

**CS22. One way out.** One module, `apps/insights/disclosure.py`, turns raw counts into published tables. No other code may. A raw count, a decrypted value, or the count of a group too small to show is never stored, logged, returned, or put in a task's arguments or result. A release holds only published values, the version of these methods, the engine and parameter versions, the date, and the names of the groups that were large enough, including one that CS15 hid and those in a withheld chart. That list of names is for CS12. It holds no count and is never returned. Each chart keeps only its latest release: a weekly run leaves the monthly charts' releases as they are.

**CS23. Sign-in.** Every community stats operation needs a signed-in, active Account, and answers with `Cache-Control: no-store`. No partner can read one.

**CS24. No links to people.** No community chart holds a name, an OPEN Code, or a link to a player. Everyone gets the same answer. The app marks "you are here" from the viewer's own rating.

**CS25. Demonstration label.** A chart that shows ratings or predictions is marked as a demonstration while OPEN's ratings are demonstration ratings (#548). A chart of plain match counts is not.

### Settled here

The plan did not settle these, or it and the issues disagree:

- **Match charts are exempt from CS15 and CS16 (CS20).** The plan hides a second group and withholds a chart with fewer than three groups, with no exception for matches. Then singles against doubles could never show, and matches by month would not open at 10 matches, as #722 asks. CS20 also says which month, weekday, format, hour, or group of predictions is under its minimum. #722 and #735 ask for no hint of that, but a missing bar would say the same.
- **A hidden count that follows only from two charts' totals is accepted.** The plan asks that no pair of tables gives a hidden count away, and #728 tests every pair. In a rare case two charts together can, and this record accepts it (see Consequences). So #728 still compares every pair, but a hidden count that follows only from two charts' lowest and highest possible totals does not fail it. Any other way to work one out does, except the pair that ADR 0164 accepts, the live predictions and the upset rate in one release. That record also accepts two rarer cases that the tests do not excuse.
- **The rating spread shows rounded counts, not percentages (CS13, CS19).** #723 lets a band show at 10 players, while the plan asks for 20 behind a percentage.
- **The state chart needs four states (CS15).** #734 says three states with 20 players. But some state will nearly always be too small, and then a second one is hidden, and three must still be left.
- **The division and state charts check for 18 on the release day (CS3).** The plan says that they check the age, not on which date. January 1 would leave out a player who is in rankings and turned 18 this year. Comparing the state chart with an area ranking could then reveal their hidden age.
- **The District of Columbia counts as a state (CS8).** #734 says only US states.
- **Match minimums count singles and doubles together (CS11).** #722 does not say.
- **Match charts cover both formats together (CS6).** The plan returns every table for one format and does not say what that means for matches.
- **25 and 20 apply to groups, not to whole charts (CS12).** A whole chart opens and closes at its minimum in CS11. Rating bands, which need only 10 players, have no gap between appearing and disappearing. A band shows only ratings, which signed-in players can already see.
- **A wrong release can be withdrawn (CS21).** The plan does not mention it.
- **A rating statistic is a stored rating, never an average (CS13).** The plan names no method. This one only orders and counts stored values, as the percentile does.
- **A large enough group that is not shown keeps its place (CS12, CS22).** This is a group that CS15 hid, or one in a withheld chart. Otherwise it would need 25 again, and the chart could change when no player did. So the release remembers its name, not its count.
- **The size ranges (CS13), the merge order (CS14), and when progress stops (CS17).** The plan gives one range as an example and no order.
- **Percentages are whole numbers (CS13).** The plan shows this only in its API sketch.
- **No chart combines two details yet (CS6).** The plan lists age by division for later (#739). It needs an amendment to this record first, because it can be compared with the age chart and the division chart.

## Consequences

What the charts can still tell someone:

- **Someone who knows most of a small group** can learn a little about the rest. If they know the ratings of 19 people in a band of 20, the median narrows down the last one. The ratings are already visible to them. What is new is only which group a player is in, and every player counted shows that detail on their profile.
- **Two releases compared.** A step in a rounded count says that the true count crossed a multiple of 10, not who joined or left. If only one known player changed, someone may guess that it was them. A group that appears or disappears says the same about its limit. For rating and age bands, which CS14 merges, the count of a hidden band can then follow too, when a merged group appears or disappears and the reader is sure that only one player changed. This is accepted (#728): it gives a count and never a name, and every player counted already shows their rating or age group to signed-in players. Apart from this and a group's own limit, a hidden count must not follow from two releases of a chart. The two prediction charts are an exception: in a rare case, two releases of one can leave only one possible count for a hidden group, which names nobody. Two releases of the live predictions can also show about what chance the engine gave one known match, which hints at a player's rating. ADR 0164 records both, and how it makes the second rarer.
- **The second hidden state can change.** CS15 hides the smallest state that is large enough. When two are about the same size, one player can change which of them is hidden. That shows which state is smaller, not who joined or left.
- **Several sources compared.** The public network stats count every rated player (ADR 0143). Next to the rating spread, they show about how many rated players are not counted, for any reason. They never show who. An area ranking lists by name the players in a region who have both place settings on, once there are 5, so someone can count a state that the chart hides. A player search by region (#384, ADR 0018) also lists by name the players there who are in search and show their city and region, with no minimum and whether or not they are rated. A small ranking lists everyone's rating, so someone can rebuild a rating spread that is withheld. None of these shows a detail that a player hid.
- **Two community charts compared.** Rounded counts and size ranges give a lowest and a highest possible total. In a rare case, two charts released close together leave only one possible total, and then a hidden count follows exactly. For matches that names nobody. For the state chart it can give the size of a state that was hidden, where every player counted already shows their state. Within one release of one player chart, tests must find no hidden count that follows exactly (#721). The live predictions can also leave one possible count through their percentages, next to the upset rate or next to the matches by format. The live predictions alone, or the upset rate alone, can do so near 200 matches ([ADR 0164](0164-live-prediction-results.md)).
- **A size and a percentage together.** The change at 40 players in CS19 falls inside the range 20 to 49, so a capped percentage can narrow the size. No chart planned today shows a percentage about people.
- **January.** Each January the age bands move by one birth year. That says something about a band as a whole, not about one player.
- **Fake Accounts** could fill a group so that one real player is the only unknown. Every player counted already shows that detail, so this gains nothing a profile does not show.

Random noise would protect more, but at OPEN's size it would swamp the real numbers. These rules lower the risk. They do not remove it.

Also:

- A player who wants to stay in rankings but out of community charts has no way to do that. A separate setting can come later if players ask.
- A provisional rating is not counted, and a match makes a rating provisional until the next replay. So a player who has just played may be missing from a release. The weekly release should run soon after the scheduled replay, which is due every 7 days with today's engine config (ADR 0060).
- With few players the charts stay closed for a long time, and early ones are coarse. The rating spread needs 50 players and three merged bands.
- The Privacy Policy must describe community stats before any chart goes live, match charts included (openpickleball/frontend#796). The settings screen must explain the way out before any player chart does (openpickleball/frontend#795).
- Who may be counted starts from `percentile_population()`. #733 and #734 add the detail settings and the age check on top of it, without changing who rankings and percentiles count, and update `.claude/rules/ratings.md`, which today allows neither.
- `apps/insights/disclosure.py` is security-sensitive. A way around it is a security bug.

## Alternatives considered

- **Ask each player to opt in.** Rejected by the maintainer: existing settings already cover each detail.
- **A new setting for community stats.** Not now: it adds a choice most players would not understand. See Consequences.
- **Count hidden details without a name.** Rejected: a player who hides an age did not agree to have it counted.
- **Apply CS15 and CS16 to match charts.** Rejected: a match count names nobody, and the public network stats already give the total, rounded.
- **Leave the state chart out of CS15.** Not chosen: no total is shown, so the hidden states are hard to work out by subtraction. But one rule for every player chart is easier to check.
- **Smaller minimums, such as 5.** Rejected: a common practice for public health and education tables is 10 or more, and US health statistics mark rates from fewer than 20 cases as unreliable ([research](../insights/02-research.md)).
- **Random noise.** Rejected: see Consequences.
- **Live charts.** Rejected: someone could watch a chart change when one player changes a setting.
