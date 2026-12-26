# 0164. Live prediction results and the upset rate

- Status: Accepted
- Date: 2026-12-26
- Amends: [ADR 0153](0153-rules-for-community-stats.md) (a release of their own for these two charts, and four accepted cases of what they can still give away)

This answers issue #735. ADR 0153 already has the size rules for both charts. This record settles what they count, where they are shown, when they are made again, and which risks are accepted.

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

- `get_prediction_results` gives both charts beside the published test, not `get_community_insights`. They answer the same question as the test, and need the same care in reading.
- Each group has its chance range, a rounded number of matches, the mean chance, and how often it came true, in whole percents. A group under 20 matches has no rates (CS20).
- **The number of matches is a lower bound:** 200, or the rounded groups added up when that is more. It follows from what the chart shows, so it adds nothing about a hidden group.
- A published chart names its engine version and parameter fingerprint. ADR 0153 says that a release holds the versions (CS22). The community answer leaves them out by its own code, and that stays so. A sparse chart leaves them out: a missing one would tell that no replay ever ran from a few matches (CS17).
- Each chart carries its method in short sentences, for the app to show.

### When the charts are made again

These two charts have a release of their own, apart from the other weekly charts. It is replaced at most once a week, and only when at least 20 matches of both charts are new (`NEW_PREDICTED_MATCHES`). Until then the last release stays as it is, with its date and its engine version. Why 20 is under case 3 below.

- **A match is new when it was recorded on a later UTC day than the last release.** A match recorded that day or earlier, and confirmed or replayed only afterwards, enters the charts without counting.
- **A match recorded again is not new.** A correction, a restored match, or a voided upload sent again leaves the charts as one row and comes back as another. Twenty of those cancel out, and one really new match would stand alone. So a match does not count when it corrects another, or when a match with exactly the same players on the same day was recorded by the day of the last release. The teams, the score, and the status of that earlier match are not looked at.
- **Both rules can leave out a match that is new,** such as a second match between the same players that day. One kind of repeat still counts: a match voided and sent again under another date or with another player, without a correction.
- **Only a match that is in both charts now counts.** An even match does not: it is not in the upset rate. A pending, held, or voided match does not, and neither does one that waits for a replay.
- **The rule holds for sparse charts and their progress too.** The two progress counts side by side could otherwise hint that a match had even chances.
- **The first release waits for nothing.** There is no release to compare it with.
- **Nothing else causes a release:** not a new engine or parameter version, a change to the methods, a voided match, or a deleted Account.
- **A withdrawal keeps the release's date.** One withdrawn chart leaves the other. Both come back together, under the same rule, so a withdrawn chart can be gone for weeks.
- **The number of new matches is compared in memory only.** It is never stored, logged, returned, or put in an error.
- **The same daily task makes this release,** after the weekly one and in its own transaction. It is tried also when the weekly release failed. An error in one leaves the other, fails the task, and is tried again the next day. So is a run with too few new matches.

### What the charts can still give away

The maintainer accepted these four cases on 2026-12-26. The first three give a count of matches and how they turned out. The fourth is about one match, and through it about a player.

**The pair: these two charts compared.** Below 40 percent, a group of the upset rate is two live groups added together: the upsets from 0 to 10 percent are the live matches from 0 to 10 and from 90 to 100. The rounded counts and the whole percentages can then leave only one possible answer for a live group that shows as "fewer than 20". A made-up example:

| Chart | Group | Shows |
| --- | --- | --- |
| Live predictions | 0 to 10 | 20 or more matches, 0% won |
| Live predictions | 90 to 100 | Fewer than 20 |
| Upset rate | 0 to 10 | 20 or more matches, 20% upsets |

Only 20 matches in the first group and 5 in the hidden one fit, and the team with the higher chance lost all 5. In a rough simulation with made-up chances this happened in about 2 or 3 of 1,000 releases with 200 to 500 matches, and in fewer after that. The simulation did not use the mean chances, which can narrow it further.

**Case 1: one chart alone, right at 200 matches.** A chart that shows has at least 200 matches. When the groups cannot hold more than 200 between them, each one is as large as it can be, and every hidden count follows. In the simulation: 2 of 80,000 made-up releases of exactly 200 matches, and none with more. Two releases compared can do it with more matches as well, most likely near 200: a reader who assumes that no match was voided can add 20 to the lowest total of the release before. This was found after the maintainer's decision. It is recorded here with case 1 because it too gives counts only.

**Case 2: the live predictions next to the matches by format.** The matches by format give a lowest and a highest total for the same matches, and the live percentages narrow the groups that show. Together they can leave one answer for a hidden group. The simulation found none. Since the matches by format move on every week and these charts may not, the two totals are often from different days, which makes it rarer still.

**Case 3: two releases compared.** Someone who knows which matches are new, and the chances of all but one, can see which group the last one went to. That shows about what chance the engine gave that match. A match that is in the live predictions and not in the upset rate had even chances.

- **What it reveals:** the chance is worked out from the ratings of the players, so it hints at a rating. Signed-in players can see most ratings anyway, and a player of the match already sees their own change. New is a hint about a player whose ratings nobody can see: one with a deleted or an inactive Account.
- **What the 20 new matches do:** the last match is one of at least 20 that were recorded since, not the only one. Repeats of the last kind above can still make up some of the 20. After a quiet week, one new match no longer stands alone.
- **What they do not do:** stop someone who can work out the others. An organizer who records 19 matches knows those 19, and also chooses when the 20th arrives. The rule lowers the risk and does not remove it.

`check_hidden_counts` excuses the pair by name, in one release and never over two. It excuses nothing for the other cases, since the made-up community of the tests does not reach them.

### What the rule itself shows

- **The date.** A new release says that at least 20 more matches of both charts were recorded and replayed by that day. When a release could already have been made the day before, and that day's run worked, it also says that there were fewer that day. That is so within a week, and across its end when the last release is from before the week that just ended. That is a number of matches and names nobody. Someone who adds matches of their own can turn it into the exact number of the others.
- **A date that does not move.** Someone who knows every new match, and counts 20 of them, learns that the run failed or that one is not in both charts. It may be pending, disputed, held, voided, waiting for a replay, left out by the engine, recorded again (a correction, or the same players on the same day), or even. The same players on the same day can also be an earlier second match of theirs, one that counts or not. If they can rule out the rest, it was even, before any release shows it. This is case 3 again: the same reader, who must know all the others, learns about the chance of one match. That a date can show it, and can hint at an earlier match, was found after the maintainer's decision. Counting even matches too would close it, but then a release could change the upset rate by a single match.
- **A chart that is null** says only that it was withdrawn, or never made.

## Consequences

- Every release covers all matches again, with the newest replay's chances. After an engine upgrade the whole chart moves to the new version at once, with its next release. Until then it names the version it was made with. There is no chart by version.
- A chart can be weeks old, and it can still hold a match that was voided since. Its method text says so, and the app shows the date.
- Rows with two versions stop these two charts, and no longer the other weekly ones. That can only happen when a replay did not replace every row.
- In a quiet time the charts stand still while the other weekly charts move on.
- With few matches both charts stay sparse. They need 200 matches after a full replay.
- The chances rest on demonstration ratings, so both charts are marked as demonstrations (CS25).

## Alternatives considered

- **Keep the chance from the day of the match.** It is closer to what a player saw. But it needs append-only rows, which ADR 0162 rejected, and would mix engine versions, which CS11 forbids.
- **Count provisional rows too.** Rejected: they name no version.
- **Always count team A.** Rejected: an organizer may list the winners first, and then the chart would show that every prediction came true.
- **Count both teams.** Rejected: 100 matches would pass the minimum of 200.
- **Show the rounded total of all matches.** Rejected: next to the groups it would narrow the hidden ones.
- **Give percentages in only one of the two charts, or release only one.** Either removes nearly all of the pair case, or all of it. Rejected: that case names nobody, and both charts are what the issue asks for.
- **Accept case 3 as it is,** with a release every week. Rejected: in a quiet week one new match would stand alone.
- **Not count a match when one of its players has a pending, disputed, or voided match that day.** It would catch more repeats. Rejected: someone who knows every other new match could then tell from a date that does not move that X or Y, in the one match X against Y, has such a match with someone else. OPEN shows those only to the players in them.
- **A higher minimum, such as 1,000 matches.** Rejected: it closes the charts for a long time, and two releases can be compared at any size.
- **Leave out matches with a deleted or inactive player.** Rejected: the chart would change when an Account is deleted, and that change would show the same thing.
