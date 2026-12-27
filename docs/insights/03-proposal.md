# Insights: proposal

**Status:** approved by the maintainer on 2026-12-20, with the decisions in section 8. What is built is tracked in the sub-issues of [#719](https://github.com/openpickleball/backend/issues/719).
**What is built:** [README.md](README.md) defines every number the API gives, and wins where this page differs.
**Improvement over time:** [tested on made-up players](05-improvement.md) in #740. No measure was good enough, and the decision is open.
**Read first:** [findings](01-codebase-findings.md) and [research](02-research.md).

## Summary

Extend the Insights section the app already has, in three steps.

| Step | What players get | What it waits on |
| --- | --- | --- |
| **Launch** | Close-game record, streaks, point share trend, activity calendar, variety of play, standing. Community: rating spread, growth, play by weekday, formats, and how predictions turned out. One share card. | Privacy foundation, Privacy Policy update |
| **Next** | Results versus expected, upsets, best wins, partner results versus expected, peak rating, win chance. Community: rating by age and by division, states, upset rate, live calibration. | openpickleball/engine#191, and enough players |
| **Later** | Rating impact simulator, season recap, finer geography, improvement over time | More play, and more evidence |

The launch set needs no age, division, or place data, and most of it works for a player with five matches.

### Where this differs from the brief

| The brief says | What I found | What I propose |
| --- | --- | --- |
| The app uses Expo | It is a SvelteKit web app | Choose charts for the browser only |
| Cover simple, stats-heavy, and social modes | None exists. Simple view is planned without Insights | One Insights design with a short top and full detail below, plus share buttons. Simple view stays without Insights |
| Show a reliability band | There is no tested rating range | Show the reliability level over time. Add a band if engine#60 succeeds |
| Use the calibration chart as proof that OPEN is accurate | The evidence is one club, and ratings are demonstrations | Title it "How our predictions turned out" and show the misses too |
| Put "Y% reliability" on a card | The app shows levels, never the number | Show New, Building, or Reliable |
| Include only players who have consented | Existing settings already cover each detail | Included until the player opts out, through those settings. Approved |
| Say "31 so far" under a locked chart | An exact small count can identify people | Show rounded progress, for OPEN as a whole only |
| Always include "not specified" for gender | Signup requires one of two divisions | Label charts as divisions. Approved |
| Show how fast players improve | The pool average stays near 3.5 by design | Hold it until there is a valid measure |

## 1. Insight catalog

**Privacy tiers**

- **P1, own:** the player's own data, seen only by them.
- **P2, shown already:** uses facts about others that every signed-in player can already see.
- **P3, community count:** totals over matches or players, with no age, division, or place.
- **P4, community group:** broken down by age, division, or place. The strictest rules apply.

### My Insights

| Insight | Question it answers | Chart | Data | Minimum | Tier | Priority |
| --- | --- | --- | --- | --- | --- | --- |
| Rating history (exists) | How has my rating moved? | Line, with a strip showing the reliability level | Rating history | 1 change | P1 | Launch |
| Reliability explained (frontend#576) | Why does it say Building? | Three-step meter and text | Reliability level | 1 rating | P1 | Launch |
| Where you stand (frontend#366) | How do I compare? | Bar with a marker | Stored percentile | 20 players in the pool | P2 | Launch |
| Close games | Do I win the tight ones? | Two-part bar | Game scores | 5 close games | P1 | Launch |
| Point share trend | Am I winning more of the points? | Dots and a rolling line | Game scores | 5 matches | P1 | Launch |
| Streaks | What is my best run? | Row of win and loss marks | Match results | 3 matches | P1 | Launch |
| Activity calendar | How often do I play? | Calendar heatmap | Date played | 1 match | P1 | Launch |
| Variety of play | How many different people do I play with? | Two numbers | Partners and opponents | 3 matches | P1 | Launch |
| Format split (exists) | Am I stronger in singles or doubles? | Paired bars | Stats by format | 3 matches in each | P1 | Launch |
| Results versus expected (#55) | Did I beat my rating's prediction? | Dots around a zero line | Engine expected and actual share | 5 predicted matches | P1 | Next |
| Upsets, for and against | Which surprises was I part of? | List with the win chance | Engine win chance before the match | 1 upset | P2 | Next |
| Best wins | Who is the toughest team I beat? | Short list | Ratings at match time | 3 wins | P2 | Next |
| Partner results | Who do I play above expectation with? | Bars around zero | Engine expected share, by partner | 5 matches together | P2 | Next |
| Opponent strength | How do I do against stronger teams? | Bars by rating gap | Ratings at match time | 5 matches in a group | P1 | Next |
| Peak rating (#174) | What is my highest rating? | Marker on the history line | Engine peak | Set in #174 | P1 | Next |
| What raises reliability (#567) | What should I do next? | One sentence | Engine path | 1 rating | P1 | Next |
| Win chance (#261) | What are our odds? | One percentage | Engine | A rating for all players | P2 | Next |
| Standing in my group | How do I compare with my age band, division, or state? | Bar with a marker | Group percentile | 50 in the group | P4 | Later |
| Rating impact simulator | What if we win 11 to 7? | Score picker and a change | Engine | A rating for all players | P2 | Later |
| Season recap | How did my year go? | Card set | All of the above | 5 matches in the year | P1 | Later |

Definitions:

- **Close game:** decided by 2 points or fewer. The label is "Close games", not "clutch", because it measures results and not nerve.
- **Upset:** the engine gave the winning team less than a 40 percent chance.
- **Partner results** lead with the best partnerships. There is no "worst partner" list and the copy never assigns blame.

### Community Insights

| Insight | Question it answers | Chart | Minimum | Tier | Priority |
| --- | --- | --- | --- | --- | --- |
| Rating spread | Where do I sit among OPEN players? | Histogram with "you are here" | 50 players in a format | P3 | Launch |
| Growth | Is OPEN growing? | Monthly columns | 10 matches in total | P3 | Launch |
| When people play | Which days are busiest? | Seven bars | 100 matches | P3 | Launch |
| Format popularity | Is it mostly doubles? | Two-part bar | 100 matches | P3 | Launch |
| How our predictions turned out | Can I check the engine? | Predicted versus actual, with a diagonal | None: uses the published evaluation | P3 | Launch |
| Live predictions | Does it hold on OPEN matches? | The same chart | 200 predicted matches, 20 in each group | P3 | Next |
| Upset rate | How often does the underdog win? | Bars by win chance | 200 predicted matches, 20 in each group | P3 | Next |
| Rating by age band | How do ratings vary by age? | Median and middle half, by band | 20 in every band shown | P4 | Next |
| Rating by division | How do ratings vary by division? | Median and middle half | 20 in each division | P4 | Next |
| Where people play | Where is OPEN active? | Tile map of states, player counts only | 20 in each of 3 states | P4 | Next |
| Time of day | When are games on? | Heatmap | 200 matches with a start time | P3 | Later |
| Age band by division | How do both combine? | Small multiples | 20 in every cell | P4 | Later |
| Improvement over time | How fast do players improve? | Not decided | Needs a valid measure first | P3 | Later |

The state map never compares ratings. Groups that have not played each other are not on the same footing, so a "strongest state" chart would be wrong.

## 2. Data reality plan

OPEN starts with no rated players, so the sparse state is the normal state for months. It gets designed first.

| State | When | What the player sees |
| --- | --- | --- |
| **Empty** | Nothing to show | One sentence and one button, such as "Record a match". No ghost chart |
| **Sparse** | Some data, under the minimum | What is true so far, and what unlocks the rest |
| **Full** | At or above the minimum | The chart, its main point in words, and "How this works" |

**My Insights** sparse states may use exact numbers, because they are the player's own:

> **Close games.** You have played 2 close games and won 1. Play 3 more to see your record here.

**Community** sparse states use rounded progress, for OPEN as a whole:

> **Rating spread.** This chart opens when 50 players have an established doubles rating. More than 30 so far.

Under 10, it says "We're just getting started." A chart broken down by age, division, or place never shows progress for a group. It says only "Not enough players yet to show this without pointing at someone."

| Insights | Empty | Sparse | Full |
| --- | --- | --- | --- |
| History, calendar, streaks | "Your first counted match starts this" | Shows what exists, such as one dot or one filled day | Full chart |
| Close games, point share, variety, formats | "Record a match" | Plain counts, with no percentage | Chart with a percentage |
| Expected, upsets, partners, opponent strength | "We compare results once everyone in the match has a settled rating" | List of matches, with no average | Chart with an average |
| Where you stand | "You'll see this when your rating is Reliable" | "Not enough rated players yet" | Bar with a marker |
| Peak, win chance, reliability path | Hidden until there is a rating | One value | The same |
| Rating spread, growth, weekday, formats | "We're just getting started" | Rounded progress | Full chart |
| Predictions | Never empty | Published evaluation | Evaluation and live results side by side |
| Age, division, state | Hidden from the page | "Not enough players yet" | Full chart |
| Season recap | Not offered | Not offered | Cards |

**Good with small numbers:** history, calendar, streaks, close games, point share, and the published predictions chart.
**Must wait for players:** rating spread, age, division, states, live predictions, and upset rate.

## 3. Privacy design

> The rules are now numbered in [ADR 0153](../adr/0153-rules-for-community-stats.md). Where this section differs, the record wins.

### What we are protecting

Signed-in players can already see each other's ratings. What they cannot always see is age, division, and place. A chart must never help someone learn a detail that a player chose to hide.

### Who is counted

**Decided on 2026-12-20:** players are included until they opt out. No new setting is needed, because existing ones cover it:

| Setting a player already has | Turning it off also means |
| --- | --- |
| "Appear in rankings" | Not counted in any community chart about players |
| Age | Not counted in age charts |
| Gender division | Not counted in division charts |
| City and region, or area rankings | Not counted in state charts |

- Adults start with all of these on. The ranking setting already decides who counts toward percentiles (ADR 0109), so this extends a rule players have today.
- **A chart only ever uses details the player already shows to signed-in players.** A hidden age is never counted, not even anonymously.
- Players under 18 are never counted. The ranking setting is locked off for them, and the age, division, and state tables check the age as well.
- Opting out takes effect at the next release of that chart: weekly or monthly. Deleting an account works the same way.
- Opting out never hides a chart from the player.
- The settings screen and the Privacy Policy must say this in plain words before any chart goes live.
- **Match totals** (growth, weekday, formats, upset rate, live predictions) count matches, not people, so they include every counted match, as the network stats already do.

The catch: someone who wants to stay in rankings but out of community charts has no separate switch. One can be added later if players ask.

### Groups

- **Age:** 18 to 29, then 10-year bands, then 70 and over. Age is worked out once a year, as of January 1, so a birthday never moves anyone between bands. Five-year bands wait until every band holds at least 100 players.
- **Division:** men's division and women's division. A player who hides their division is left out, and the chart says so.
- **Place:** state only. Metro areas need a mapping table that does not exist, so they come later. City and club are never used.
- **Rating:** bands of 0.5. Group statistics are a median and a middle half, rounded to 0.1.
- Nothing is ever inferred from a name, a picture, or where someone plays.

### Rules the backend enforces

1. **Fixed tables only.** The only choice a player gets is singles or doubles. There are no filters to combine.
2. **Minimum size.** A count needs 10. Any rating statistic or percentage about people needs 20. A group appears at 25 and disappears under 20, so one person cannot switch it on and off.
3. **Rounded counts.** Totals round down to the nearest 10, as in ADR 0143. Group sizes show as ranges, such as "20 to 49".
4. **Second cell hidden.** If one group is hidden, the next smallest is hidden too. With fewer than three groups showing, the whole chart is withheld. No total is shown that would reveal the gap. Division has only two groups, so it shows both or neither.
5. **Merge before hiding.** Neighboring age and rating bands merge until each is large enough.
6. **Monthly release.** P4 tables change once a month and P3 tables once a week, never live. Only the latest release is served.
7. **No extremes.** Percentages about people stop at "under 10%" and "over 90%" for groups of 20 to 40, and at 5% and 95% above that. The highest and lowest ratings are never shown.
8. **One path out.** A single module turns raw counts into published tables. Raw counts are never stored, logged, or returned.
9. **Sign-in required everywhere,** with `Cache-Control: no-store`.
10. **No links to people.** A community chart never names or links to a player.

### Tests that must pass

- Add or remove one made-up player, and check that no hidden group can be worked out from the two releases.
- Try every pair of published tables and check that no hidden cell follows by subtraction.
- Call every Insights operation signed out, with an inactive account, and with a partner token, and get a refusal.
- Include a 17-year-old, a player who opted out, a player who hides the detail, and a deleted player, and check that the output is the same as without them.

**What remains.** These rules lower the risk but do not remove it. Someone who already knows most of a small group could still learn a little. Adding random noise would protect more, but at OPEN's size it would swamp the real numbers.

### Personal insights about other people

- My Insights is visible only to the player at launch. The existing stats and partner pages keep their `stats_visibility` rule.
- When a partner's or opponent's account becomes inactive, they appear as "Inactive player" or "Deleted player", as today. Per-match expected values for that match are withheld, since a hidden rating could be worked out from them. The match still counts in the player's totals.
- Mixed and gendered doubles use the overall doubles prediction, so nothing reveals a division.

### Draft page for players: "How community stats work"

> **Community stats show OPEN as a whole, never one person.**
>
> You are included unless you opt out. Turn off rankings in Settings and you are left out of every chart about players. Hide your age, division, or city and region, and you are left out of the charts that use it. The change shows at the next update, within a month.
>
> We only use details you already show to other signed-in players.
>
> We show a group only when it has at least 20 players. We round the numbers. We don't count players under 18.
>
> Totals about matches, such as how many were played this month, include every counted match and name nobody.
>
> You can see every chart whether or not you are counted. Everything here is free.

This also needs a new Privacy Policy version, an updated purpose in the personal data inventory, and a decision record. The policy must be published before any of it goes live.

## 4. Design

### Page structure

```
Insights (yours)                    Community
  [ Doubles | Singles ]               [ Doubles | Singles ]
  Where you are now                   Where you sit
  Your rating over time               How our predictions turned out
  How you play                        How OPEN is growing
    close games, points, streaks      When and what people play
  Who you play with                   Who plays (next)
  When you play
```

Community is one link from your own Insights page. There is no new tab in the phone's bottom bar.

### One design in place of three modes

| The brief's mode | How it is covered |
| --- | --- |
| Simple | Simple view has no Insights. On the standard page, every section still opens with one plain sentence |
| Stats-heavy | "See the details" under each section opens the full chart and its table |
| Social | A Share button on the sections that have a card |

### Wireframes

**Close games**, in the standard view:

```
CLOSE GAMES
You won 9 of 14 close games.
[############################|----------------]
 Won 9                         Lost 5
Games decided by 2 points or fewer.   See the details >
```

As a share card:

```
+--------------------------+
|  OPEN                    |
|  9 of 14                 |
|  close games won         |
|  openpb.org              |
+--------------------------+
```

**Rating over time**

```
3.8 |                      .--o
3.6 |        .--o---o--o--'
3.4 |  o--o-'
    +-------------------------------
     Sep    Oct    Nov    Dec
     [New     |Building            ]   <- reliability level
```

**Where you stand**

```
Your doubles rating is higher than 64% of ranked players.
|------------------------------o------------------|
0                              64                100
```

**Point share, streaks, variety**

```
POINTS WON                 STREAKS                 VARIETY
You win 53% of points.     Best run: 5 wins        11 partners
60|    .  .                W W L W W W W W L W     19 opponents
50|--.----.---.--          oldest        newest    Playing with more
40| .                                              people helps reliability.
```

**Activity calendar**

```
     Oct        Nov        Dec
Mon  . . # . .  # . . .    . # .
Wed  # # . # #  # # # .    # # .
Sat  . # # . #  # . # #    # . #
You played on 24 days. Busiest day: Wednesday.
```

**Rating spread**

```
How doubles ratings are spread among OPEN players
            ___
        ___|   |___
    ___|   |   |   |___
___|   |   | ^ |   |   |___
2.0-2.9  3.0 3.5 4.0 4.5-8.0
             You are here (3.6)
```

**How our predictions turned out**

```
When we gave a team this chance...   ...they won this often
100% |                          .'
 75% |                  o   .'
 50% |          o   o  .'
 25% |    o   .'
     +---------------------------
       20%   40%   60%   80%
On the line means the prediction matched what happened.
Based on 285 doubles matches at one club. Small groups are marked.
How this works >
```

**Growth, weekday, and formats** are plain labeled bars with the number at the end of each bar.

### Visual rules

- Use existing tokens only. Main marks are `secondary`, a second series is `muted`, and axes are `faint`. Never draw data in `line`: its contrast is too low.
- Green and red mean a rating went up or down, and nothing else. Wins and losses use a filled or hollow mark and a letter.
- Never use color alone. Use position, shape, pattern, or a label as well.
- Text contrast is at least 4.5 to 1, and marks at least 3 to 1.
- Every chart has a one-sentence summary, a table behind "See the numbers", and keyboard access to its points.
- Numbers come from the API as sent. The app never works out a rating figure.
- Sections with ratings or predictions carry one Demonstration label. Plain counts do not.

### Chart library

I built a minimal page with each option on 2026-12-20. Sizes are JavaScript added on top of an empty Svelte page.

| Option | Added, gzipped | Accessibility | Fit |
| --- | --- | --- | --- |
| **Our own SVG parts (recommended)** | Our code only | Full control, already tested in the rating chart | Uses tokens directly |
| Our own SVG with `d3-scale` and `d3-shape` | Up to 13 KB | The same | Add only when a chart needs it |
| LayerCake | About 18 KB | Ours to build | Layout help only |
| Chart.js | About 59 KB | Canvas: no elements for a screen reader | Colors must be passed in by code |
| ECharts | About 178 KB | Generated descriptions | Heavy, with its own style |
| LayerChart | About 193 KB | Pointer tooltips, so we would add keyboard support | Tried and rejected earlier |

**Recommendation: no library.** The launch charts are bars, dots, lines, and grids. Split the existing chart into shared parts (frame, axis, bars, tooltip, data table), then build on them. This matches the team's earlier decision, and it keeps the app fast on older phones.

## 5. Share cards

| Card | Shows | Priority |
| --- | --- | --- |
| Rating | Rating, format, reliability level, "Demonstration rating" | Launch |
| Close games, streak | One number and one line | Next |
| Season recap | Matches, days played, best run, rating change | Later |

- The player taps Share, sees the exact picture, and chooses what to include. Nothing is shared automatically.
- The picture is drawn in the browser and passed to the phone's share sheet, or saved. **The server never creates a public page or image.**
- The only link is to sign up or sign in. It carries no player code.
- **Cards never name another player.** Names are visible only to signed-in players, so no setting allows one on a public picture. A recap says "your most frequent partner", with no name.
- Cards are not offered before 18.
- A rating card always shows the reliability level and the Demonstration label until official ratings launch.

## 6. Architecture

### Where each number comes from

| Group | Computed | Stored | Refresh |
| --- | --- | --- | --- |
| Close games, points, streaks, calendar, variety | On request, from counted matches | No | Live |
| Percentile | Already stored | Yes | 15 minutes |
| Expected results, upsets, best wins, partners | By the engine during updates and replays | Yes, one row per match and format | With ratings |
| Win chance, simulator | On request, by the engine | No | Live |
| P3 community tables | Celery task | Published values only | Weekly |
| P4 community tables | Celery task | Published values only | Monthly |
| Published predictions chart | By hand, from the evaluation report | In the repository | Each evaluation |

### Pieces

- **`apps/insights`**, a new Django app:
  - `personal.py`: a fixed number of queries, however many matches.
  - `community.py`: builds the raw groups in memory. Age and division are encrypted, so the task decrypts them in the worker and groups them in Python. It never logs a value.
  - `disclosure.py`: the only way from raw counts to a published table. It applies every rule in section 3.
  - `CommunityRelease`: the latest published tables as JSON, with the method version, date, and engine version.
- **Per-match results**, in `apps/ratings`: the append-only row already decided on #55. This plan asks engine#191 to include each match's win chance before the match, and the overall doubles values for mixed and gendered matches. Without the second, category matches cannot be used safely.
- **Win chance in bins:** the engine puts point share in bins today, not win chance. Add an engine function for it, so the backend does no math of its own.
- **Tasks** run on the existing `ratings` queue, under a lock, and replace a release in one transaction. A failed run keeps the last one.
- **Cache:** community tables through the existing Valkey cache, cleared on release. Personal insights are not cached at launch.

### Endpoints

All need a signed-in, active Account. None is open to partners. Operation names are in brackets.

| Endpoint | Returns | Step |
| --- | --- | --- |
| `GET /api/v1/me/insights/summary` (`get_my_insights`) | Close games, points, streaks, variety, by format | Launch |
| `GET /api/v1/me/insights/activity` (`get_my_activity`) | Matches per day, for a year | Launch |
| `GET /api/v1/insights/community` (`get_community_insights`) | Every published table for one format | Launch |
| `GET /api/v1/insights/predictions` (`get_prediction_results`) | Bins from the evaluation, and later from OPEN matches | Launch |
| `GET /api/v1/players/{code}/stats/performance` (#55) | Expected and actual, per match and average | Next |
| `GET /api/v1/me/insights/highlights` (`get_my_highlights`) | Upsets and best wins | Next |
| `GET /api/v1/players/{code}/stats/partners` (exists) | Adds results versus expected, for the player only | Next |

Issue #55 plans the performance endpoint to follow privacy settings. I suggest limiting it to the player's own Account first.

```python
class ShownState(StrEnum):
    EMPTY = "empty"
    SPARSE = "sparse"
    READY = "ready"

class CloseGames(Schema):
    state: ShownState
    won: int
    lost: int
    needed: int               # more close games until "ready"; 0 when ready

class CommunityGroup(Schema):
    label: str                # "30 to 39", already merged where needed
    share: int | None         # whole percent
    median: float | None      # rounded to 0.1
    middle_low: float | None
    middle_high: float | None
    size: str | None          # "20 to 49"

class CommunityTable(Schema):
    key: str                  # "rating_spread", "rating_by_age"
    state: ShownState
    minimum: int
    progress_at_least: int | None   # rounded down, P3 tables only
    groups: list[CommunityGroup]
    demonstration: bool

class CommunityInsights(Schema):
    rating_format: OfficialRatingFormat
    released_on: date | None
    method_version: str
    tables: list[CommunityTable]
```

A withheld table says only `sparse`. It never says which group fell short.

### At 100 times the volume

- **Community pages do not slow down.** They read one stored row, whatever the size.
- **Building P3 tables** is a few grouped queries a week.
- **Building P4 tables** means decrypting a few values per included player once a month, in batches.
- **Personal insights** depend on one player's matches. Add a cache only if a very active player's page gets slow.
- **Per-match rows** grow with matches, at one to two a match if only the latest replay's values are kept. Keeping every replay's rows would not scale. #702 asks the same question, and one answer should cover both.
- **The real limit is the rating engine itself,** which #703 already covers. Insights adds no new trigger.

## 7. Proposed work, for Phase 4

Reuse #55, #174, #261, #567, frontend#366, and frontend#576. Fix frontend#655 first, since the new sections would add to the double loading. New issues would be roughly:

| Area | New issues |
| --- | --- |
| Backend privacy | Decision record, disclosure module, privacy tests |
| Backend data | `apps/insights`, personal endpoints, community release, predictions endpoint, sparse and full seed data |
| Engine | Win chance in bins, and additions to engine#191 |
| Frontend shared | Chart parts, accessible table and summary, empty and sparse states |
| Frontend pages | One per launch group, the Community page, the methods page and settings wording |
| Cards and docs | Rating card, Privacy Policy version, developer docs |

**Order:** decision record and policy text, then the disclosure module, then community charts. My Insights work can start at once, but it goes live only after the policy describes the new stats.

The full draft is in [04-issues.md](04-issues.md).

## 8. Decisions

**Decided by the maintainer on 2026-12-20**

1. **Who is counted:** everyone who can be, until they opt out. Existing settings are the opt-out.
2. **Simple view:** it stays simple, with no Insights.
3. **Modes:** one design, with details and share buttons.
4. **Division:** fine as a chart label. A profile still says "Man" or "Woman" (frontend#559).

**Approved as recommended, the same day:**

5. **Minimum sizes:** 10 for counts, 20 for rating statistics, and 50 to open the rating spread. The existing percentile minimum rises from 5 to 20, which changes ADR 0109.
6. **Predictions chart at launch:** it shows one club's published results, misses included, with the limits stated on the chart.
7. **Public network stats:** the status page stays public and is separate from Insights.
8. **Season:** the recap follows the calendar year. The first full one would cover 2027.
9. **Timing:** My Insights ships before the pilot, and community charts after.
