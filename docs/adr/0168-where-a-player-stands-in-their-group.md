# 0168. Where a player stands in their age group or division

- Status: Accepted
- Date: 2026-12-27
- Amends: [ADR 0153](0153-rules-for-community-stats.md) (CS24: the backend may compare the player's own rating with a published chart, for that player only), and [ADR 0077](0077-leaving-rankings.md) and [ADR 0109](0109-rating-percentiles.md) (one more read of `ranking_visibility`, the player's own, only to say why they have no standing)
- Amended by: [ADR 0170](0170-shown-ratings-never-below-2.md) (#863: each rating sent is the shown one, never below 2.0)

This answers issue #738. The maintainer accepted it on 2026-12-27. It is built: `GET /api/v1/me/insights/group-standing`, `get_my_group_standing`, from `apps/insights/group_standing.py`.

## In short

Yes, this is safe, if the answer comes only from the charts OPEN already publishes.

OPEN releases two charts each month: ratings by age and ratings by division (#733). Each group in them shows its median and the top of its middle half. The player's own rating next to those two numbers says enough: "Top 25% of the women's division". OPEN counts nobody again, so the answer cannot tell the player anything about others that the chart does not already tell every signed-in player.

The part by state is left out. The state chart shows no ratings, so there is nothing to compare with.

## What the maintainer decides

1. **Build it this way, from the published charts only?** Recommended: yes. A count made for each player could be a little more exact, but it could give others away (see "Alternatives considered").
2. **Three answers: "Top 25%", "Top half", and "Around or below the middle"?** Recommended: yes. The last one is plain and not harsh. The other choice is to show nothing to those players, but an empty space would tell them the same.
3. **Leave the state part out of #738?** Recommended: yes. #734 does not unblock it, because that chart will show no ratings either.
4. **Is "counted" judged by today's settings?** Recommended: yes. The player must meet the chart's own rules now. OPEN cannot say whether a player was in the last release, because it keeps no list of who was, and should not start one. So a player who starts to count after a release can see a standing before they are in the chart themselves, for up to a month.
5. **Only the player sees it?** Recommended: yes. Not on the profile, not for partners, and with no share button in the first version.

## Context

- Issue #738 asks for a wide band such as "top 25%", never an exact value, in a group of at least 50 players that the player is counted in.
- A signed-in player can already look up most of what matters here one player at a time: anyone's singles and doubles ratings, and the age and gender division of those who show them. What a player hides must stay hidden.
- The percentile ([ADR 0109](0109-rating-percentiles.md)) says where a player stands among everyone in rankings. It is a whole number from 0 to 100, refreshed every 15 minutes, and any signed-in player can read it.
- The charts by age and by division ([ADR 0153](0153-rules-for-community-stats.md)) count only adults who are in rankings, show that detail, and have an established rating that is not provisional. A published group has a size range, a median, and a middle half, rounded to 0.1.
- The maintainer said on 2026-12-26 that gender division is not a big secret. This proposal does not lean on that. It keeps the existing settings and the under-18 defaults for both details.

## Decision

### The rule

For each format and each detail, take the player's group in the last monthly release and compare the player's current stored rating with two published numbers:

| Answer | When | In the app |
| --- | --- | --- |
| `top_25` | The rating is at least 0.05 above the top of the middle half | "Top 25% of the women's division" |
| `top_50` | Otherwise, the rating is at least 0.05 above the median | "Top half of the women's division" |
| `middle_or_below` | Otherwise | "Around or below the middle of the women's division" |

A published number can be up to 0.05 lower than the stored rating behind it. The extra 0.05 covers that. So the answer never claims more than is true: for `top_25`, at least 75 percent of the ratings counted in the group are lower than the player's, and for `top_50` at least half are.

It can claim less. A player just over a line may get the answer below it. When nearly everyone in a group has about the same rating, even the best player in it can get "Around or below the middle", which is why the words say "around". In 3,000 made-up groups of 50 to 400 players, built with the code that makes the division chart, no player's answer was too high. 23.9 percent of the players really had 75 percent of the group below them, and 22.3 percent were told "Top 25%".

An example with made-up numbers. The women's division shows a median of 3.4 and a middle half from 3.0 to 3.9:

| Player's rating | Compared with | Answer |
| --- | --- | --- |
| 4.10 | 3.95 or more | Top 25% |
| 3.94 | Under 3.95, but 3.45 or more | Top half |
| 3.42 | Under 3.45 | Around or below the middle |

The backend compares the stored rating with the two limits and rounds no rating (hard rule 2).

### The groups

- **Division:** the men's or the women's division, as in the chart.
- **Age:** the band in the chart that holds the player's age on January 1 of the release's year. The chart merges small bands, so the answer uses the chart's own name for the group, such as "50 and over".
- **Never both together** (CS6), and never a city, club, or metro area.
- **Singles and doubles only**, each on its own.

### When it shows

All of these must hold:

- **The player counts by the chart's own rules today:** in rankings, showing that detail, 18 or older, with an established rating that is not provisional. For the age group, 18 or older on January 1 of the release's year.
- **The chart shows,** with its own minimums. The division chart needs both divisions, and the age chart three groups.
- **The group has at least 50 players.** The published size range says so: "50 to 99" or more. "20 to 49" is not enough.
- **The rating and the chart come from the same engine and parameter version.** A release names its version (CS22). After an engine upgrade the standing waits for the next monthly release.

The player's own part is checked on each request, so a player who leaves rankings or hides the detail loses the standing at once. The chart changes once a month. The answer gives the date of the release and the `demonstration` flag (CS25).

### When it does not show

The answer goes only to the player, so it may say why. The backend gives a fixed reason, and the app words it:

| Why | Suggested words |
| --- | --- |
| Under 18, or not yet 18 on January 1 | "This is for players 18 and older." For the age group: "This is for players who were 18 on January 1." |
| The player is not in rankings | "This is for players who appear in rankings." |
| The player hides the detail | "This is for players who show their age to other players." The same for the division |
| No rating, or not established | "You'll see this once your rating is established." |
| The rating is provisional | "This comes back after the next full recalculation." |
| The chart is sparse, or the group is under 50 | "Not enough players yet to show this without pointing at someone." |
| There is no release, it was withdrawn, the versions differ, or anything else is missing | "This isn't available right now." |

The first row that fits is the one given. The age comes first, because a player under 18 cannot turn on rankings. The words about settings are facts, not a push: if the app links to a setting, it should also say what turning it on shows to others. The last two rows say nothing about how close a group is to 50.

`percentile_population()` still decides who counts. The operation reads the player's own `ranking_visibility` only to give the reason. ADR 0077 and ADR 0109 let no other code read that setting, so this amends both.

### Who sees it

Only the player, through one operation under `/api/v1/me/insights/`, with `Cache-Control: no-store`. It takes no player's code. Partners, the profile, player search, the rating card, and the data export do not get it. Nothing is stored for any player, so Account deletion has nothing to remove.

### What a build must keep

- It reads the stored release and the player's own row, and never the group's players. A test should prove it: change every other player's rating, and the answer stays the same until the next release.
- It compares decimal numbers as they are written, as `disclosure.py` does when it rounds. In floats, 3.9 plus 0.05 is a little under 3.95, and a tie could then count as higher.
- It never reads or returns `large_enough`, which names hidden groups (CS22).

## What it reveals about others

**In the worst case: nothing beyond the chart.** The answer is worked out from three things: the published chart, the player's own data, and the version of the release. Any signed-in player can read the chart. The version says at most that an engine upgrade came after the release. So whatever someone learns here about another player, they could already learn from the chart, whose risks ADR 0153 lists and accepts.

This was checked against the attacks we could think of, with made-up numbers:

| Attack | With this design |
| --- | --- |
| **Watching your own answer.** Others join or leave the group | Between releases it moves with your own rating, settings, or age, never because of who is in the group. An engine upgrade or a withdrawn chart can end it early, for everyone. On release day it moves with the chart, which everyone can read |
| **Several accounts, or friends, pooling answers.** Ratings of 3.90, 3.94, and 3.95 in one group | They find the edge at 3.95, which is the chart's 3.9 plus 0.05. They do not find a stored rating or a count |
| **Filling a group with fake accounts** | Gains what it gains in the chart: ADR 0153 covers it. The answer adds nothing, and needs 50 players where the chart needs 25 to show a group and 20 to keep it |
| **Next to the age and division charts** | It is the same two numbers. There is no second count to subtract from the first |
| **Age next to division.** Someone reads both answers | Two published charts read side by side. ADR 0153 covers that pair |
| **Next to the percentile.** You are at 60 among everyone, and in the top 25% of your group | It hints that your group is rated lower than the others. The two charts show that already |
| **Next to area rankings and visible ratings.** Someone looks up everyone by name | They learn from the lookups. The answer holds no rank, position, or count to check them against |
| **Players near an edge.** You go from 3.94 to 3.95 | Your answer changes because you did. Nobody else's does |
| **A group near 50.** It falls from 50 players to 49 | The answer goes away for all its members on release day. The chart's size changes from "50 to 99" to "20 to 49" on the same day |

And the people in it:

- **Someone who hides their age or division,** or leaves rankings, is out of the chart from the next release. Their own standing stops at once, and nobody else can see that it did. The answer never uses a detail that another player hid when the chart was made. One hidden since then stays in the chart's numbers until the next release, as today (CS5).
- **Players under 18** are never counted and get no standing. A player who joined at 13 to 17 starts with rankings and both details private. Turning 18 changes nothing by itself.
- **Inactive and deleted Accounts** stay in the chart until the next release, as today (CS5). They get no answer, since they cannot sign in.
- **Blocked players.** OPEN has no way for one player to block another. If it gets one, nothing changes here, because the answer names nobody.

**What it does tell others** is what the player chooses to say. A player who shares "Top 25% of 50 to 59" shares their age band. That is one reason for no share button now.

## Consequences

- The build is small: one read-only operation, with no new table, task, or migration. Issue #738 was sized M, and this is closer to S.
- It opens late. It waits for the chart to show and for 50 counted players in the group. A smaller division waits longer than a larger one.
- It can be up to a month behind, and a player who just played has no standing until the next replay, like the percentile.
- "Top 25%" is about the counted players only: adults who appear in rankings and show that detail. The app should say "of the players counted".
- A withdrawn chart takes the standing with it.
- The Privacy Policy already says that the app can mark a player's own rating on a chart, and that only they see it. The build run should check whether it needs a sentence about the words "Top 25%".
- The build gives ADR 0077, ADR 0109, and ADR 0153 their "Amended by" lines. It also updates `docs/insights/README.md`, `CONTEXT.md`, and the rules files.
- A narrower band such as "Top 10%" would need a new number in the chart, and so a new record.

## Alternatives considered

- **Do not build it.** This is also safe, and the percentile already answers "how do I compare?". Not recommended, because the chart already gives the same answer to anyone who reads it carefully, and this only puts it in words.
- **Count each player's exact place in the group, live.** Rejected: a player could watch it. Say you are in the age band 40 to 49 with 52 others, and 39 of them are rated lower, exactly 75 percent. Rosa, who is 40 on her profile, enters rankings with a higher rating than yours. If your answer drops to "Top half" (39 of 53, or 73.6 percent), she was already 40 on January 1. If it does not move, she may have turned 40 since. That hints at her birth month. Several accounts with ratings close together could also find someone's exact stored rating at the edge.
- **The same count, once a month.** Better, but still a second count of the same people. It sits next to the chart, so the two could be compared, and it needs a stored row about each player.
- **Store exact limits for each group each month.** Rejected: they would be the stored ratings of two players, while the chart shows them rounded to 0.1 on purpose.
- **Let the app do it alone, from the chart.** Just as safe, and CS24 already lets the app mark "you are here". Not chosen, because each app would have to repeat the rules on who counts, the age on January 1, the merged bands, and the version.
- **An exact percentile in the group.** Rejected by the issue, and in a group of 50 each place is about two percentage points, so the number would give the exact place (ADR 0074 shows no player their position).
- **Five bands, with "Top 10%" and "Bottom 25%".** Rejected: 10 percent of 50 is five people, the chart has no number for it, and "Bottom 25%" helps nobody.
- **The chart's own minimum of 25, then 20.** Rejected: the issue asks for 50.
- **Appear at 60 and disappear under 50,** so that one player cannot switch it on and off (as CS12 does at 25 and 20). Not needed: it can change only once a month, and the chart's size range shows the same step.
- **Show it to players who are not counted.** It would reveal nothing. Rejected because the issue asks that the player is counted, and it is fair: those who see the comparison also let themselves be counted.
- **By state.** Not offered. The state chart gives sizes and never ratings, since players in states that have not played each other cannot be compared (CS8), and #734 waits for more players. A median for each state would need a new chart and its own record. Area rankings already show the best rated players of a region.
