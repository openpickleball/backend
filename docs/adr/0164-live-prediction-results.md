# 0164. Live prediction results and the upset rate

- Status: Accepted
- Date: 2026-12-26
- Amends: [ADR 0153](0153-rules-for-community-stats.md) (one more accepted case of a hidden count: these two charts compared with each other)

This answers issue #735. ADR 0153 already has the size rules for both charts. This record settles what they count, where they are shown, and one accepted risk.

## Context

`get_prediction_results` showed one fixed table: how the engine's predictions turned out in a published test, at one club and with settings OPEN does not use. Players and the maintainers should also see how the predictions turn out in OPEN's own matches.

[ADR 0162](0162-store-what-the-engine-reports-for-each-match.md) stores team A's chance to win for each counted match. Every full replay replaces all rows. So OPEN does not keep the chance it held on the day of a match.

## Decision

### What is counted

- **A live prediction is the chance in the newest full replay.** The replay works out each chance from the matches before that match, never from its own result. All rows come from one engine and one set of parameters, as CS11 asks. A chance can differ from what OPEN showed on the day, and the method text says so.
- **A live update's row waits for the next replay.** It names no version, and it is provisional (hard rule 3).
- **Counted matches only (CS4), over all time,** singles and doubles together. Doubles uses the overall row, never a category row. A match the engine gave no chance is left out. New players are included, and the method text says that their ratings are uncertain.
- **Each match counts once, for one team.** The last bit of the first byte of the SHA-256 of the match's OPEN Code picks it. The code is random and is issued before anyone sees it, so the choice cannot follow the result, and it is the same in every release.
- **The upset rate is about the team with the lower chance.** A match with even chances has none, so it is left out of this chart only.
- **The engine groups the chances** (`group_win_predictions`) and works out the means (hard rule 2).

### What is shown

- Both charts are part of the weekly release, and `get_prediction_results` gives them beside the published test, not `get_community_insights`. They answer the same question as the test, and need the same care in reading.
- Each group has its chance range, a rounded number of matches, the mean chance, and how often it came true, in whole percents. A group under 20 matches has no rates (CS20).
- **The number of matches is a lower bound:** 200, or the rounded groups added up when that is more. It follows from what the chart shows, so it tells nothing of a hidden group.
- A published chart names its engine version and parameter fingerprint. ADR 0153 keeps versions out of the community answer, and that stays so. A sparse chart leaves them out: a missing one would tell that no replay ever ran from a few matches (CS17).
- Each chart carries its method in short sentences, for the app to show.

### One accepted case: these two charts compared

The maintainer accepted this on 2026-12-26. Below 40 percent, a group of the upset rate is two live groups added together: the upsets from 0 to 10 percent are the live matches from 0 to 10 and from 90 to 100. The rounded counts and the whole percentages can then leave only one possible answer for a live group that shows as "fewer than 20".

A made-up example:

| Chart | Group | Shows |
| --- | --- | --- |
| Live predictions | 0 to 10 | 20 or more matches, 0% won |
| Live predictions | 90 to 100 | Fewer than 20 |
| Upset rate | 0 to 10 | 20 or more matches, 20% upsets |

Only 20 matches in the first group and 5 in the hidden one fit, and the team with the higher chance lost all 5.

- **What it reveals:** how many matches a small group has, and how they turned out. Never a player, and never which matches.
- **How rare it is:** in a rough simulation with made-up chances, about 2 or 3 in 1,000 releases with 200 to 500 matches, and fewer after that. The simulation did not use the mean chances, which can narrow it further.
- **What stays refused:** the same with any other pair of charts, and a hidden count that follows from one of these charts alone. `check_hidden_counts` excuses this pair by name and nothing else.

## Consequences

- Every release covers all matches again, with the newest replay's chances. After an engine upgrade the whole chart moves to the new version at once. There is no chart by version.
- Rows with two versions stop the whole weekly release, as for the rating spread. That can only happen when a replay did not replace every row.
- With few matches both charts stay sparse. They need 200 matches after a full replay.
- The chances rest on demonstration ratings, so both charts are marked as demonstrations (CS25).

## Alternatives considered

- **Keep the chance from the day of the match.** It is closer to what a player saw. But it needs append-only rows, which ADR 0162 rejected, and would mix engine versions, which CS11 forbids.
- **Count provisional rows too.** Rejected: they name no version.
- **Always count team A.** Rejected: an organizer may list the winners first, and then the chart would show that every prediction came true.
- **Count both teams.** Rejected: 100 matches would pass the minimum of 200.
- **Show the rounded total of all matches.** Rejected: next to the groups it would narrow the hidden ones.
- **Give percentages in only one of the two charts, or release only one.** Either removes nearly all of the accepted case, or all of it. Rejected: the case names nobody, and both charts are what the issue asks for.
