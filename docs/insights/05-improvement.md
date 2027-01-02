# Can OPEN show a player that they improved?

**Status:** a recommendation from a test on made-up players ([#740](https://github.com/openpickleball/backend/issues/740)). The maintainer has not decided yet, and nothing is built.
**Every number:** [the results file](05-improvement-results.md), made by one command ([below](#run-it-again)).

## Recommendation

**Show no improvement measure for now**, to players or as a community chart. We tested six, and none is good enough.

- **"Your rating went up this year" means almost nothing by itself.** Of the players whose skill did not change, about half ended the year with a higher rating.
- **In doubles, no measure works.** With false alarms held to about 5%, the best one found 15% of the players who clearly improved, and 35% of those who improved a lot.
- **In singles, two measures come close** for players OPEN already knows well. Both still miss more than half of the clear improvers.
- **No measure can see everyone getting better.** If all players improve together, their matches look exactly the same as if nobody had. So a chart of "how fast do players improve?" can't be made from match results. It could even rise when nobody improves.

The rating history can stay as it is. It should not be described as improvement.

## What we tested

We made pools of 240 players who play for two years. We know each one's true skill, so we can check every answer. In the second year some improve, some stay level, and some get worse.

The engine OPEN uses (1.2.0, parameter set `v2`) rated every match. The script works out no rating itself.

The first run used engine 1.1.0 and `v1`. Its rating points were 2.28 times larger, so every number below that is in rating points was changed to the same step in `v2`. The players stayed the same, with one exception. The ends of the scale differ: 0.0 to 8.0 in `v2` is about 2.2 to 5.7 in `v1` units, where `v1` goes from 2.0 to 8.0. So a few more of the made-up players have a true skill outside what the engine can rate: in the usual pools, about 1 in 75 instead of 1 in 440, by their skill before or after their true change. The results stayed about the same: no share in the page's tables moved by more than half a point.

| What varies | Values |
| --- | --- |
| True change in the second year | +1.14 (20% of players), +0.57 (10%), none (40%), -0.57 (10%), -1.14 (20%) |
| Matches a year | 12, 26, 52, or 104 |
| Joined | A year before the measured year, three months before it, or at its start |
| Starting skill | From 0.5 to 6.0. Every rating starts at 3.0 |
| Format | Singles and doubles. In doubles, 24% always play with the same partner |

**How big are these changes?** On the engine's scale, a player who improves by 0.57 goes from an even match to winning about 64% of the points, or about 11-6. At 1.14 it is about 76%. This page calls them a clear and a large improvement.

### The measures

| Name in the results | What it is |
| --- | --- |
| `since_start` | Rating now, minus the first rating |
| `year_change` | Rating now, minus the rating a year ago |
| `standing` | Change in the share of players rated lower |
| `beat_expected` | Share of points won, minus the share the engine expected, over the year |
| `same_opponents` | Share of points against the same opponents, second half of the year minus the first |
| `two_halves` | A rating made only from the second half's matches, minus one made only from the first half's |

A player needs 10 matches in the year to be shown anything. `same_opponents` also needs 3 opponents met in both halves, and `two_halves` needs 5 matches in each half. Each measure is tried on everyone, and on players with an established rating at both ends of the year. `standing` is tried only on the second group, the only one with a standing.

### What "good enough" means

We set these limits before the first run and did not change them. They are our choice, so the results file gives the numbers for judging by others. A measure must do all of this in both formats:

- Show at most 5% of level players as improving (6% allows for chance in the test), and at most 10% in any group of them.
- Show at most 1% of the players who got worse as improving.
- Find at least 50% of the players at +0.57, and 80% at +1.14.

Each measure got its own cutoffs, by format and number of matches, set on separate made-up pools to give about 5% false alarms. **This helps every measure.** OPEN could not set such cutoffs from real matches, because nobody knows a real player's true skill.

## Results

Established players only. Without that limit the two best measures, `year_change` and `beat_expected`, find fewer improvers and praise more level newcomers.

| Measure | Singles: false alarms | Found at +0.57 | Found at +1.14 | Doubles: false alarms | Found at +0.57 | Found at +1.14 |
| --- | --- | --- | --- | --- | --- | --- |
| `since_start` | 4.4% | 10.4% | 16.4% | 4.5% | 6.9% | 11.4% |
| `year_change` | 5.3% | 40.6% | 80.5% | 4.6% | 13.5% | 32.2% |
| `standing` | 5.5% | 31.7% | 61.9% | 5.1% | 12.0% | 26.7% |
| `beat_expected` | 4.9% | 42.0% | 82.2% | 4.8% | 15.0% | 35.4% |
| `same_opponents` | 5.5% | 17.2% | 38.3% | 5.0% | 8.7% | 19.0% |
| `two_halves` | 5.5% | 14.6% | 30.8% | 4.9% | 8.0% | 9.9% |

If we count any rise at all, instead of using a cutoff, false alarms are 47% to 52% for every measure.

### Noise

In doubles, a level player's rating moved up or down over the year with a standard deviation of 0.27. A true gain of 0.57 raised it by only 0.16 on average, so luck is larger than the signal. In singles the two were 0.20 and 0.28.

Ratings also move less than skill. A true gain of 1.14 raised the rating by 0.54 in singles and 0.32 in doubles.

### Who is wrongly praised

- **New players.** This is why the table leaves them out. Everyone starts at 3.0, so a good newcomer climbs without getting any better. For level players who joined at the start of the year, false alarms with `year_change` were 27% in singles and 20% in doubles.
- **Partners of improving players.** In doubles, take a level player whose regular partner improved by 1.14. False alarms were 15% with `year_change`, 17% with `beat_expected`, and 22% with `standing` (121 players). Match results can't separate two people who always play together.

### Players with few matches

With one match a month, 20% or fewer of the clear improvers were found by the two best measures, even among established players: 18% to 20% in singles and 11% to 15% in doubles. These groups have only about 55 players each, so read them as rough.

With two matches a week, the two best measures work much better in singles: 54% found at +0.57 and 95% at +1.14, with about 4.5% false alarms. In doubles they still found only about 18% and 42%.

About 61% of all players had an established rating at both ends and enough matches to be shown a value.

### When everyone improves

We ran every test pool again with 1.14 added to everybody's gain. All 40 pools in each format gave exactly the same matches, so every measure gave exactly the same answer. The engine sees only the gap between two teams, and so do the scores.

This has a second effect. In a pool that is getting better, a player who keeps pace looks level, and a player who stays the same looks worse. Every measure here says how a player changed **compared with the people they play**, never on its own.

We also tried new players joining at the old level while the others improve. The others gained 1.14 in skill, and their average rating rose by 0.02 to 0.03.

The average can also be wrong the other way. We tried weaker new players, who start 1.6 lower, in a pool where nobody improves on average. The players who were already there gained about 0.13 in rating, by beating the newcomers. (We added this after the first run.)

### If the noise or the pairing is different

The test assumes how much a player's form varies from match to match, and that people mostly play others near their level. We tried other values:

| Case | Singles, found at +0.57 and +1.14 | Doubles, found at +0.57 and +1.14 |
| --- | --- | --- |
| Main case | 42%, 82% | 15%, 35% |
| No change in form | 54%, 89% | 18%, 42% |
| Twice the change in form | 28%, 60% | 12%, 20% |
| Random opponents and partners (added after the first run) | 50%, 87% | 19%, 49% |

All rows are `beat_expected` for established players. Where another measure finds more in doubles, it is by about one point at +0.57.

`beat_expected` meets every limit in singles when form never changes, and so does `year_change`, just: 10.0% false alarms among level players who joined three months before the year, where the limit is 10%. It was 10.3% in the first run. With random opponents `beat_expected` misses one limit by a little: 10.5% false alarms, against 10%, among level players who joined three months before the year (373 players, a gap that chance could explain). In doubles nothing comes close in any case.

## If the maintainer wants something anyway

This is an option, not the recommendation. `year_change` for singles only, for players with an established rating at both ends of the year and about 50 or more matches in it.

- **Who sees it:** only the player, in their own Insights. A chart for anyone else would invite the wrong conclusion. A community average would follow who joins, not who improves.
- **What it says:** "compared with the people you play", never "you improved".
- **What it would miss:** 64% of the clear improvers with one match a week, and 46% with two. It found 86% and 95% of the large ones.
- **What it still gets wrong:** some players who joined shortly before the year. Among level ones who joined three months before it, false alarms were 9.5% in the main case, and 10% to 12% in the other three.
- **What it needs first:** a check on real matches of how much a rating moves by chance.

`beat_expected` finds slightly more, but it is harder to explain. It also fades once the rating catches up.

## What made-up players can't show

- **How much real players improve,** and how many do. Our mix is a guess.
- **How much form really varies.** Our value comes from [the evaluation's simulated leagues](https://github.com/openpickleball/evaluation), where it is also assumed, not measured player by player.
- **Real habits.** People stop playing, get hurt, change groups, and improve in jumps. Ours improve in a straight line and never stop playing.
- **Real pools.** Ours is one group of 240 who can all meet. Small or separate groups are harder.
- **Other kinds of matches.** Every match here is one league game to 11 with side-out scoring. The engine gives self-reported matches less weight.
- **A new engine or parameter set.** Run the command again when either changes.

## Run it again

```bash
uv run python -m scripts.compare_improvement_measures --output docs/insights/05-improvement-results.md --workers 8
```

It takes about 4 to 5 minutes with 8 workers and needs no database. The seeds are fixed, so `git diff` shows nothing when the results are the same. Add `--seeds 2` and another output file for a quick look.
