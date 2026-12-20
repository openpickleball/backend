# Insights: research

Researched on the web on 2026-12-20. Source links are left out at the maintainer's request. Competing rating systems appear as Platform A and Platform B, because project rules bar naming them.

Each claim has a mark:

- **[read]** the page itself was opened and read. Most pages were read through a summarizing tool, so check exact wording before quoting it.
- **[snippet]** seen only in a search result. Treat it as a lead.

No rating data from any other platform was collected or used.

## What this changes in our thinking

1. **"Others charge for this" is only partly true.** Platform A gives away percentile, peak rating, the match simulator, and average partner and opponent ratings. It charges for trends, clutch record, upset wins, streaks, and metro rankings. OPEN should say "free, with the method shown" and not claim that everyone else charges.
2. **Showing how predictions turned out is a real gap.** None of the rating platforms we read shows players a calibration chart.
3. **The recap became a paid feature elsewhere,** and reaction was mostly annoyed. A free one is worth building once there is a season to recap.
4. **Frequent players skew older.** Simple wording and large type matter.

## Facts about the sport

- 24.3 million people aged 6 and over played in the US in 2025, up from 4.2 million in 2020. Women were 42.9 percent. About 7.5 million played 8 or more times (industry participation study, about 18,000 respondents a year). [read]
- People aged 13 to 24 had the highest participation rate in 2025. [read]
- In 2023 the largest group of all players was 25 to 34 (2.27 million), just ahead of 65 and over (2.09 million). Among frequent players the largest was 65 and over (1.35 million), then 55 to 64 (0.92 million). [read]
- A 2023 tour study reported 48.3 million US adults had played at least once in a year, with an average age of 34.8. It uses a different definition, so the two totals do not compare. [read]
- A 2025 medical journal survey of 1,758 adults who play at least monthly found a mean age of 62.7, with 56 percent aged 65 or over. It recruited through social media ads, so it is not representative. [read]
- We did not find a free, current table by age, gender, and region. The full industry report is paid. [snippet]

**What it means for OPEN.** "Who plays" depends on the definition. OPEN's members choose to join, so every chart must say "OPEN players", never "pickleball players".

## Feature ideas from other products

### Platform A (pickleball ratings)

- Free: rating, reliability percentage, peak rating, percentile, win-loss record, average partner and opponent rating, average points won, a match simulator, and mixed and age-based ratings. [read]
- Paid, $19.99 a year: rating trend, clutch record, wins as favorite, upset wins, longest win streak, active days, performance by skill level, scouting report, metro rankings, and a monthly recap to share. [read]
- Peak rating counts only after the first 8 matches, so an early swing is not a "career high". The mixed rating needs 5 matches. [read]
- The 2025 recap showed match count, record, year-high rating, and most frequent partner, with a minimum of 5 matches in each category. [read]

### Platform B (tennis and pickleball ratings)

- Record, lowest and highest rating, and highest-rated opponent beaten, with 6 and 12 month filters. [read]
- A dot per match, placed by date and opponent rating, colored by win or loss. [read]
- A four-part chart of opponent strength against percentage of games won. [read]
- Full performance stats and the second decimal of a rating are paid. [read]
- We could not check its pickleball analytics.

### Lichess (free, open source chess)

The site refused automated reading, so these come from its public source code.

- 17 measures, including result, rating gain, and opponent rating. [read]
- A weekly rating distribution, with the wording "You are better than X of Y players". [read]
- Insights are visible to friends by default, and the server enforces it. [read]
- Players without an established rating are told so. [read]

### Chess.com

- Its paid Insights product is being retired. Basic stats, including percentile and a 90-day rating change, list no membership requirement. Advanced stats are paid. [read]

### Strava

- The 2026 year in review is for subscribers, on mobile only, and needs at least three activities. [read]
- Each scene can be shared. A person can remove their picture and comparisons before sharing, and can opt out of being compared. [read]

### Sports forecasting and open source

- A well-known forecasting site compared predicted chances with actual results in bins, against a diagonal line. The page is gone. [snippet]
- It also showed skill scores, because a chart can look well calibrated while predicting little. [snippet]
- A tennis statistics site lists only players with 10 or more matches in 52 weeks. [snippet]
- Open source projects offer rivalries, hypothetical matchups, timelines, and achievements. [read]

### Popular third-party articles

- One 2026 article charted rating distribution, average rating by age, gender by age, and events by rating, to answer "am I good enough for a tournament?" It says its data covers tournament entrants only and that self-selection explains some of the age gap. [read]
- Two others covered rating by age and the gender gap. Both pages now return an error. [snippet]
- These show that such charts get published. We found no figures on how popular they are.

### Known problems with stats

- Platform A said many players avoided playing or recording matches because even a win could lower their rating. It changed its formula in November 2026. [read]
- It also says one result can move a rating more when match history is short. [read]
- Commentators describe rating anxiety and players choosing partners to protect a rating. These are opinion pieces, not studies. [read]
- Doubles ratings cannot tell who hit the winning shots. [read]
- We found no solid source on partner blame. Treat it as a design risk, not a finding.

## Small-number privacy practice

### Minimum group sizes

| Body | Rule |
| --- | --- |
| US Medicare agency | Hide 1 to 10, and any percentage that reveals them [read] |
| US health statistics (CDC) | Hide 1 to 9. Rates from under 20 cases are marked unreliable [read] |
| California health guideline | Hide under 11 when a risk score is high. Hide a second cell when the first can be worked out [read] |
| US education privacy office | No fixed number. Three is the bare minimum, and most states use 10 [read] |
| English hospital data | Hide 1 to 7 and round the rest to the nearest 5 [read, on a mirror] |

California's guideline also expects a base population of at least 20,000 before a table skips review. OPEN will not meet that for years. We borrow its methods and cannot claim to meet it.

### Other lessons

- **Suppression does not stop differencing.** Comparing two overlapping tables, or last week's with this week's, can reveal one person. Rounding helps. [read]
- **Serve fixed tables, not open queries.** Pre-checked tables are the simplest safe design. Limits on request rate are a weak fix. [read]
- **Noise can be averaged away** when people can ask many different questions with the same answer. [read]
- **"Everyone in this group" is a disclosure** even in a larger group. Percentages near 0 or 100 should be capped. [read]
- **A minimum count is necessary but not enough** for averages. [read]
- **Sparse areas leak first.** In 2018 a fitness heatmap exposed military bases, because few other people were active there. [read]
- **Ages 13 to 17:** we found no separate threshold from any authority. A stricter rule is OPEN's own choice.
