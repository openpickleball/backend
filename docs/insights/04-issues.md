# Insights: draft issues

**Status:** approved by the maintainer on 2026-12-20. The issues are created once this plan is on `main`. After that, GitHub is the source of truth and this page is a record.

## Summary

| Repository | Launch | Next | Later | Total |
| --- | --- | --- | --- | --- |
| backend | 11 | 5 | 5 | 21 |
| frontend | 12 | 8 | 2 | 22 |
| engine | 0 | 1 | 0 | 1 |
| **All** | 23 | 14 | 7 | **44**, plus the epic |

## Before creating these

1. Merge these planning docs, so the links in each issue work.
2. Create the milestone `Insights v1` in backend, frontend, and engine, with no due date and this description:

   > Goal: every signed-in player gets free personal and community insights, with the method shown and privacy enforced by the backend. Done when: the Launch and Next issues of the Insights epic are closed.

3. Create issues in the order below, replacing each draft ID (such as B2) with its real number.
4. Add each one to the epic as a sub-issue, and to the repository's project board.
5. Launch and Next issues get the milestone. Later issues don't, so the milestone can close.

Every label used already exists in its repository.

## Existing issues this plan uses

These stay where they are, under their current epics. The new epic links them.

| Issue | Change proposed |
| --- | --- |
| backend#55, results versus expected | Comment: limit it to the player's own Account first |
| engine#191, per-match results from a replay | Comment: also return each match's win chance before the match, and overall doubles values for mixed and gendered matches |
| backend#174 and frontend#365, peak rating | None |
| backend#261, win chance | None |
| backend#567 and frontend#576, reliability | None |
| backend#702, rating change on every match | Comment: settle per-match storage once, for both |
| frontend#366, where you stand | Comment: the Insights plan covers where it shows |
| frontend#655, double loading | None. Do it before F3 |

## Approved assumptions

These follow section 8 of the proposal:

- The minimums are 10, 20, and 50, and the percentile minimum rises to 20 (B10).
- The predictions chart launches with one club's published results (B5, F9).
- The recap follows the calendar year (B18).
- My Insights ships before the pilot, and community charts after.

## All issues, in creation order

| ID | Repo | Step | Title | Size | Labels | Depends on |
| --- | --- | --- | --- | --- | --- | --- |
| B1 | backend | Launch | Record the rules for community stats in an ADR | S | documentation, area:players, area:security, priority:p1 | None |
| B2 | backend | Launch | Build the module that makes community stats safe to publish | M | enhancement, area:security, area:ratings, priority:p1 | B1 |
| B3 | backend | Launch | Publish weekly community stats about matches | M | enhancement, area:api, area:matches, priority:p1 | B2 |
| B4 | backend | Launch | Publish how ratings are spread among OPEN players | M | enhancement, area:api, area:ratings, priority:p1 | B3 |
| B5 | backend | Launch | Serve how the published predictions turned out | S | enhancement, good first issue, area:api, area:ratings, priority:p1 | None |
| B6 | backend | Launch | Serve a player's close games, points, streaks, and variety of play | M | enhancement, area:api, area:matches, priority:p1 | None |
| B7 | backend | Launch | Serve a player's matches per day for the activity calendar | S | enhancement, good first issue, area:api, area:matches, priority:p1 | None |
| B8 | backend | Launch | Add development data for empty, sparse, and full Insights | M | enhancement, area:infra, priority:p1 | None |
| B9 | backend | Launch | Test that Insights never reveals one person | M | enhancement, area:security, priority:p1 | B4, B5, B6, B7 |
| B10 | backend | Launch | Raise the percentile minimum from 5 to 20 players | S | enhancement, good first issue, area:ratings, priority:p1 | None |
| B11 | backend | Launch | Document the Insights API and its methods | S | documentation, good first issue, area:api, priority:p2 | B4, B6 |
| B12 | backend | Next | Serve upsets, best wins, and results by opponent strength | M | enhancement, area:api, area:ratings, status:blocked, priority:p2 | backend#55, engine#191 |
| B13 | backend | Next | Show partner results compared with what was expected | S | enhancement, area:api, area:ratings, status:blocked, priority:p2 | backend#55, engine#191 |
| B14 | backend | Next | Publish rating by age band and by division | M | enhancement, area:ratings, area:security, priority:p2 | B4, B9 |
| B15 | backend | Next | Publish the number of rated players by US state | M | enhancement, area:players, area:security, priority:p2 | B4, B9 |
| E1 | engine | Next | Group win predictions and compare them with results | S | enhancement, math, priority:p2 | None |
| B16 | backend | Next | Publish live prediction results and the upset rate | M | enhancement, area:ratings, status:blocked, priority:p2 | B3, E1, backend#55, engine#191 |
| B17 | backend | Later | Simulate how a score would move a rating | M | enhancement, area:api, area:ratings, needs-decision, priority:p2 | backend#261 |
| B18 | backend | Later | Serve a player's season recap | M | enhancement, area:api, priority:p2 | B6, B7 |
| B19 | backend | Later | Show where a player stands in their age band, division, or state | M | enhancement, area:ratings, area:security, needs-decision, priority:p2 | B14, B15 |
| B20 | backend | Later | Publish play by time of day, and rating by age and division together | M | enhancement, area:matches, area:security, priority:p2 | B14 |
| B21 | backend | Later | Find a fair way to measure improvement | M | area:ratings, type:spike, needs-evidence, priority:p2 | None |
| F1 | frontend | Launch | Split the rating chart into shared chart parts | M | enhancement, code-quality, design, priority:p1 | None |
| F2 | frontend | Launch | Add the summary, number table, and unlock states every chart uses | M | enhancement, accessibility, design, priority:p1 | F1 |
| F3 | frontend | Launch | Show close games and points won on Insights | M | enhancement, priority:p1 | F2, B6, frontend#655 |
| F4 | frontend | Launch | Show streaks, variety of play, and the format split | S | enhancement, good first issue, priority:p1 | F2, B6 |
| F5 | frontend | Launch | Show an activity calendar | M | enhancement, priority:p1 | F2, B7 |
| F6 | frontend | Launch | Show reliability over time under the rating chart | S | enhancement, good first issue, priority:p1 | F1 |
| F7 | frontend | Launch | Add the Community page with the rating spread | M | enhancement, priority:p1 | F2, B4 |
| F8 | frontend | Launch | Show growth, busiest days, and formats on the Community page | S | enhancement, good first issue, priority:p1 | F7, B3 |
| F9 | frontend | Launch | Show how our predictions turned out | M | enhancement, priority:p1 | F7, B5 |
| F10 | frontend | Launch | Explain community stats in the app and in Privacy settings | S | enhancement, documentation, priority:p1 | B1 |
| F11 | frontend | Launch | Publish a Privacy Policy version that covers Insights | S | documentation, priority:p0 | B1 |
| F12 | frontend | Launch | Let players share a rating card | M | enhancement, design, priority:p1 | None |
| F13 | frontend | Next | Show results compared with what was expected | M | enhancement, status:blocked, priority:p2 | F2, backend#55 |
| F14 | frontend | Next | Show upsets, best wins, and results against stronger teams | M | enhancement, status:blocked, priority:p2 | F2, B12 |
| F15 | frontend | Next | Show partner results compared with what was expected | S | enhancement, status:blocked, priority:p2 | F2, B13 |
| F16 | frontend | Next | Show rating by age band and by division | M | enhancement, priority:p2 | F7, B14 |
| F17 | frontend | Next | Show where OPEN is active on a map of states | M | enhancement, priority:p2 | F7, B15 |
| F18 | frontend | Next | Show live prediction results and the upset rate | S | enhancement, status:blocked, priority:p2 | F9, B16 |
| F19 | frontend | Next | Let a player check their chance in a match | M | enhancement, status:blocked, priority:p2 | backend#261 |
| F20 | frontend | Next | Add share cards for close games and streaks | S | enhancement, design, good first issue, priority:p2 | F3, F4, F12 |
| F21 | frontend | Later | Show how a score would move a rating | M | enhancement, status:blocked, priority:p3 | F19, B17 |
| F22 | frontend | Later | Show and share a season recap | M | enhancement, design, status:blocked, priority:p3 | F12, B18 |

## Epic

**Title:** Epic: Insights tab
**Repository:** backend
**Labels:** type:epic
**Milestone:** Insights v1

~~~markdown
**Problem:** Players want to understand how they play and where they stand, free and with the method shown. OPEN has the start of this and should go much further.

**Scope:** Personal insights for the signed-in player, community stats about OPEN as a whole, and cards a player can share. The plan is in [docs/insights/03-proposal.md](03-proposal.md).

**Rules that never bend:**
- Everything is free. No paid tier, locked charts, ads, or upsell.
- Nothing in Insights is served without sign-in.
- The backend enforces every privacy rule, and tests cover each one.
- Players are included in community stats until they opt out, through settings they already have. Players under 18 are never counted.
- A number from the engine links to its method. The app and the backend never do rating math.
- Ratings are demonstrations until #548 closes, and nothing says the engine is accurate.
- OPEN ratings are never described as converted from, or interchangeable with, another system's. No outside ratings are imported.
- Simple view stays simple and has no Insights.

**Related:** #55, #113, #174, #261, #567, #702, openpickleball/engine#191, openpickleball/frontend#365, openpickleball/frontend#366, openpickleball/frontend#369, openpickleball/frontend#576, openpickleball/frontend#655

**Issues:** tracked as sub-issues.

**Done when:**
- [ ] Every Launch and Next issue is closed.
- [ ] The privacy tests pass on every Insights operation.
- [ ] The Privacy Policy describes what is live.
- [ ] Later issues are closed or moved to their own epic.

**Out of scope:** Insights in Simple view, partner access to Insights, and metro, city, or club breakdowns.
~~~

## Issue bodies

The links to the plan point to the proposal in this folder. The issues on GitHub link its address on `main` instead. `EPIC` stands for the epic's number.

### B1. Record the rules for community stats in an ADR

**Repository:** backend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** documentation, area:players, area:security, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Community stats show OPEN as a whole. The maintainer decided that players are included until they opt out, through settings they already have. See "Privacy design" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Record who is counted: the ranking setting for every chart about players, plus the age, division, or place setting for charts that use that detail
- [ ] Record the minimum sizes, rounding, merging, hiding of a second group, and release schedule
- [ ] Record that match totals count every counted match
- [ ] Say what risk remains
- [ ] Amend ADR 0009, ADR 0109, and ADR 0132 where they differ
- [ ] Update the purposes in the personal data inventory

**Out of scope:**
- Any code
- The Privacy Policy text

**Acceptance criteria:**
- [ ] The ADR is accepted and listed in the ADR index
- [ ] `CONTEXT.md` defines Community Stats
- [ ] Every rule has a number that tests can name

**Privacy:** This issue sets the privacy rules for all the others. It publishes how the protection works, which the transparency rule in #579 allows.

**Minimum data before it shows:** None.

**Depends on:** Nothing.

**Size:** S
~~~

### B2. Build the module that makes community stats safe to publish

**Repository:** backend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, area:security, area:ratings, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Raw counts can point at one person. One module turns them into published tables, so no other code can skip a rule. See "Rules the backend enforces" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add `apps/insights` with `disclosure.py`
- [ ] Apply minimum sizes, the 25 and 20 appear and disappear limits, rounding, and size ranges
- [ ] Merge neighboring bands, then hide, then hide a second group
- [ ] Withhold a whole chart when too few groups are left
- [ ] Cap extreme percentages
- [ ] Give the directory its own CODEOWNERS entry

**Out of scope:**
- Reading players or matches
- Endpoints and tasks

**Acceptance criteria:**
- [ ] Every ADR rule has a test named for it
- [ ] Property tests find no hidden group that can be worked out by subtraction
- [ ] A withheld table says only that it is sparse
- [ ] Nothing in the module logs a count

**Privacy:** This is a security-sensitive area. Treat a bypass as a security bug.

**Minimum data before it shows:** Applies every minimum: 10 for counts, 20 for rating statistics.

**Depends on:** B1 (Record the rules for community stats in an ADR)

**Size:** M
~~~

### B3. Publish weekly community stats about matches

**Repository:** backend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, area:api, area:matches, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Players want to see OPEN growing, which days people play, and how much is doubles. These count matches, not people. See "Community Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add `CommunityRelease`, holding only published tables, the method version, and the date
- [ ] Add a weekly Celery task, under a lock, that replaces the release in one transaction
- [ ] Add tables for matches by month, weekday, and format, from `Match.objects.counted()`
- [ ] Add `GET /api/v1/insights/community` (`get_community_insights`)
- [ ] Cache the answer and clear it on release

**Out of scope:**
- Anything about players
- Time of day

**Acceptance criteria:**
- [ ] Every table goes through the disclosure module
- [ ] A failed run keeps the last release
- [ ] The endpoint reads one stored row, whatever the number of matches
- [ ] `openapi/openapi.json` is regenerated

**Privacy:** The answer holds published values only: no raw count, no player, and no hint of which group fell short. Sign-in is required, with `Cache-Control: no-store`.

**Minimum data before it shows:** 10 matches in total for growth. 100 matches for weekday and formats.

**Depends on:** B2 (Build the module that makes community stats safe to publish)

**Size:** M
~~~

### B4. Publish how ratings are spread among OPEN players

**Repository:** backend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, area:api, area:ratings, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** "Where do I sit?" is one of the first things a player asks. A histogram answers it. See "Community Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add a rating spread table for singles and for doubles, in bands of 0.5
- [ ] Use `percentile_population()`, so the spread and the percentile always agree on who is counted
- [ ] Return progress rounded down to the nearest 10 while the chart is sparse
- [ ] Say in the `ranking_visibility` description that turning it off leaves community stats

**Out of scope:**
- Age, division, or place
- A rank or an exact population size

**Acceptance criteria:**
- [ ] A player who leaves rankings is gone at the next release
- [ ] A provisional rating, an inactive Account, and a player under 18 are never counted
- [ ] Every band shown holds at least 10 players
- [ ] The table is marked as a demonstration

**Privacy:** The answer holds published values only: no raw count, no player, and no hint of which group fell short. Sign-in is required, with `Cache-Control: no-store`.

**Minimum data before it shows:** 50 players in the format.

**Depends on:** B3 (Publish weekly community stats about matches)

**Size:** M
~~~

### B5. Serve how the published predictions turned out

**Repository:** backend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, good first issue, area:api, area:ratings, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** OPEN can show players how often its predictions came true. The published evaluation already has the table. See "Community Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Store the published calibration table in the repository, with its source report, match count, and limits
- [ ] Add `GET /api/v1/insights/predictions` (`get_prediction_results`)
- [ ] Return each group's predicted chance, actual win rate, range, and match count

**Out of scope:**
- Results from OPEN's own matches
- Any new calculation

**Acceptance criteria:**
- [ ] The values equal the published report exactly
- [ ] The answer says it covers one club, doubles only, and a tuned configuration that is not the one in production
- [ ] Groups under 20 matches are marked as small

**Privacy:** The numbers are already public and name nobody. The endpoint still needs sign-in, like all of Insights.

**Minimum data before it shows:** None. The data is already published.

**Depends on:** Nothing.

**Size:** S
~~~

### B6. Serve a player's close games, points, streaks, and variety of play

**Repository:** backend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, area:api, area:matches, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Players want to know how they play, not only their rating. All of this comes from plain counts of their own matches. See "My Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add `GET /api/v1/me/insights/summary` (`get_my_insights`), by format
- [ ] Close games: decided by 2 points or fewer
- [ ] Point share for each match, in order
- [ ] Current and best streak
- [ ] How many different partners and opponents
- [ ] A state and what is still needed for each part

**Out of scope:**
- Anything that needs an expected result
- Another player's insights

**Acceptance criteria:**
- [ ] Counted matches only
- [ ] The number of queries does not grow with matches
- [ ] No rating is calculated
- [ ] A match with equal games won is neither a win nor a loss

**Privacy:** Only the player's own signed-in, active Account gets an answer. Partner tokens and signed-out requests are refused, with tests.

**Minimum data before it shows:** 5 close games, 5 matches for the trend, 3 for streaks and variety.

**Depends on:** Nothing.

**Size:** M
~~~

### B7. Serve a player's matches per day for the activity calendar

**Repository:** backend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, good first issue, area:api, area:matches, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** A calendar shows a player how often they play. See "My Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add `GET /api/v1/me/insights/activity` (`get_my_activity`)
- [ ] Return the number of counted matches on each day played, for up to a year
- [ ] Use `played_on`, the date as recorded

**Out of scope:**
- Time of day
- Another player's calendar

**Acceptance criteria:**
- [ ] A voided or held match is not counted
- [ ] One query, however many matches
- [ ] A range over a year is refused

**Privacy:** Only the player's own signed-in, active Account gets an answer. Partner tokens and signed-out requests are refused, with tests.

**Minimum data before it shows:** 1 match.

**Depends on:** Nothing.

**Size:** S
~~~

### B8. Add development data for empty, sparse, and full Insights

**Repository:** backend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, area:infra, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** `seed_dev_data` makes a few adults and a few matches, so most Insights charts can't be seen while building them. See "Data reality plan" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add an option that picks empty, sparse, or full
- [ ] Full passes every launch minimum, with established ratings
- [ ] Include players under 18, players who opted out, and a deleted player
- [ ] Keep the same data for the same seed

**Out of scope:**
- Production or sandbox data

**Acceptance criteria:**
- [ ] Each option works on an empty database
- [ ] Full finishes in a few minutes on a laptop
- [ ] Matches go through the normal services

**Privacy:** Made-up data only (hard rule 1). It runs only with DEBUG on.

**Minimum data before it shows:** None.

**Depends on:** Nothing.

**Size:** M
~~~

### B9. Test that Insights never reveals one person

**Repository:** backend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, area:security, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** The rules are tested one by one. This tests the whole path, from stored matches to the API's answer. See "Tests that must pass" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add or remove one player and compare two releases
- [ ] Subtract every pair of published tables
- [ ] Call every Insights operation signed out, with an inactive Account, and with a partner token
- [ ] Compare output with and without players who opted out, are under 18, or are deleted

**Out of scope:**
- New rules

**Acceptance criteria:**
- [ ] A new Insights operation with no sign-in check fails a test
- [ ] A new table is covered without writing a new test
- [ ] A deliberate rule break makes the tests fail

**Privacy:** This issue is the privacy check. Community charts do not go live until it passes.

**Minimum data before it shows:** None.

**Depends on:** B4 (Publish how ratings are spread among OPEN players), B5 (Serve how the published predictions turned out), B6 (Serve a player's close games, points, streaks, and variety of play), B7 (Serve a player's matches per day for the activity calendar)

**Size:** M
~~~

### B10. Raise the percentile minimum from 5 to 20 players

**Repository:** backend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, good first issue, area:ratings, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** A percentile among five players says little and comes close to naming a rank. See "Catalog" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Change `PERCENTILE_MINIMUM_POPULATION` to 20
- [ ] Amend ADR 0109
- [ ] Update the field description

**Out of scope:**
- Percentiles by age, division, or place

**Acceptance criteria:**
- [ ] 19 players give no percentile, and 20 do
- [ ] Stored values under the new minimum are removed at the next refresh

**Privacy:** This lowers what a percentile reveals in a small pool.

**Minimum data before it shows:** 20 players in the format.

**Depends on:** Nothing.

**Size:** S
~~~

### B11. Document the Insights API and its methods

**Repository:** backend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** documentation, good first issue, area:api, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Contributors need one place that says what each number means and how to add one safely. See "Architecture" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add `docs/insights/README.md`
- [ ] Define every measure and its minimum
- [ ] Show how to add a personal insight and a community table
- [ ] Link the engine's method pages

**Out of scope:**
- Player-facing text

**Acceptance criteria:**
- [ ] Every launch measure is defined
- [ ] A contributor can follow it to add a table through the disclosure module

**Privacy:** Explains why raw counts never leave the task.

**Minimum data before it shows:** None.

**Depends on:** B4 (Publish how ratings are spread among OPEN players), B6 (Serve a player's close games, points, streaks, and variety of play)

**Size:** S
~~~

### B12. Serve upsets, best wins, and results by opponent strength

**Repository:** backend. **Step:** Next. **Milestone:** Insights v1. **Labels:** enhancement, area:api, area:ratings, status:blocked, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Players love a win they weren't expected to get. The engine knows the chance each team had before the match. See "My Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add `GET /api/v1/me/insights/highlights` (`get_my_highlights`)
- [ ] Upset: the winning team had under a 40 percent chance
- [ ] Best wins: the highest-rated teams beaten, by rating at match time
- [ ] Results grouped by rating gap

**Out of scope:**
- Any prediction math in the backend

**Acceptance criteria:**
- [ ] Every chance and rating comes from the stored engine values
- [ ] Mixed and gendered matches use overall doubles values
- [ ] The answer is marked as a demonstration

**Privacy:** Only the player's own signed-in, active Account gets an answer. Partner tokens and signed-out requests are refused, with tests. Withhold a match's values when any other player in it is inactive, since a hidden rating could be worked out.

**Minimum data before it shows:** 1 upset, 3 wins, and 5 matches in a rating gap group.

**Depends on:** openpickleball/backend#55, openpickleball/engine#191

**Size:** M
~~~

### B13. Show partner results compared with what was expected

**Repository:** backend. **Step:** Next. **Milestone:** Insights v1. **Labels:** enhancement, area:api, area:ratings, status:blocked, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** A win rate with a partner depends on who you faced. Comparing with the expected result is fairer. See "My Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add the average difference from expected to the partner records, for the player's own Account
- [ ] Add a minimum for each partner

**Out of scope:**
- Showing it to other players
- Naming a worst partner

**Acceptance criteria:**
- [ ] Another Account's answer does not change
- [ ] Inactive and deleted partners stay merged, as today

**Privacy:** Only the player sees it. It describes a partnership and never rates the partner.

**Minimum data before it shows:** 5 matches together.

**Depends on:** openpickleball/backend#55, openpickleball/engine#191

**Size:** S
~~~

### B14. Publish rating by age band and by division

**Repository:** backend. **Step:** Next. **Milestone:** Insights v1. **Labels:** enhancement, area:ratings, area:security, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** How ratings vary by age and division is popular, and players should get it free and with care. See "Community Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add monthly tables by age band and by division, as a median and middle half rounded to 0.1
- [ ] Work out age as of January 1, in 10-year bands from 18
- [ ] Count a player only while they show that detail and appear in rankings
- [ ] Decrypt values only inside the task

**Out of scope:**
- Both at once
- Five-year bands

**Acceptance criteria:**
- [ ] A birthday never moves a player between bands during the year
- [ ] Division shows both groups or neither
- [ ] A hidden detail is never counted
- [ ] No decrypted value is logged or stored

**Privacy:** The answer holds published values only: no raw count, no player, and no hint of which group fell short. Sign-in is required, with `Cache-Control: no-store`. This is the strictest tier.

**Minimum data before it shows:** 20 players in every group shown.

**Depends on:** B4 (Publish how ratings are spread among OPEN players), B9 (Test that Insights never reveals one person)

**Size:** M
~~~

### B15. Publish the number of rated players by US state

**Repository:** backend. **Step:** Next. **Milestone:** Insights v1. **Labels:** enhancement, area:players, area:security, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Players want to see where OPEN is active. Region is free text, so it needs matching first. See "Community Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Match stored region text to US states, and leave out what doesn't match
- [ ] Add a monthly table of size ranges by state
- [ ] Count a player only while their place and area ranking settings allow it

**Out of scope:**
- Cities, clubs, and metro areas
- Comparing ratings between states

**Acceptance criteria:**
- [ ] Unmatched text is left out and never logged
- [ ] At least three states show, or none do
- [ ] No rating appears in the table

**Privacy:** The answer holds published values only: no raw count, no player, and no hint of which group fell short. Sign-in is required, with `Cache-Control: no-store`.

**Minimum data before it shows:** 20 players in each of 3 states.

**Depends on:** B4 (Publish how ratings are spread among OPEN players), B9 (Test that Insights never reveals one person)

**Size:** M
~~~

### E1. Group win predictions and compare them with results

**Repository:** engine. **Step:** Next. **Milestone:** Insights v1. **Labels:** enhancement, math, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** `evaluate` groups predicted point share, not the chance to win. Apps need the second to show players how predictions turned out. See "Architecture" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add a public function that takes predictions and returns, for each group, the average predicted chance, actual win rate, and count
- [ ] Skip predictions with no modeled chance
- [ ] Document it in `docs/behavior.md`

**Out of scope:**
- Changing ratings or calibration

**Acceptance criteria:**
- [ ] Every prediction lands in exactly one group
- [ ] The same input gives the same output
- [ ] It reproduces the published evaluation table from the same predictions

**Privacy:** Synthetic data only. Minimum sizes are the caller's job.

**Minimum data before it shows:** None.

**Depends on:** Nothing.

**Size:** S
~~~

### B16. Publish live prediction results and the upset rate

**Repository:** backend. **Step:** Next. **Milestone:** Insights v1. **Labels:** enhancement, area:ratings, status:blocked, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** The launch chart uses one club's results. This shows how predictions do on OPEN's own matches, including the misses. See "Community Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add both tables to the weekly release, from stored predictions and the engine's grouping
- [ ] Keep results apart for each engine and parameter version
- [ ] Return them beside the published evaluation

**Out of scope:**
- Grouping or prediction math in the backend

**Acceptance criteria:**
- [ ] A prediction is made before its match is counted
- [ ] Results never mix parameter versions
- [ ] The method and match count are in the answer

**Privacy:** The answer holds published values only: no raw count, no player, and no hint of which group fell short. Sign-in is required, with `Cache-Control: no-store`.

**Minimum data before it shows:** 200 predicted matches, and 20 in each group.

**Depends on:** B3 (Publish weekly community stats about matches), E1 (Group win predictions and compare them with results), openpickleball/backend#55, openpickleball/engine#191

**Size:** M
~~~

### B17. Simulate how a score would move a rating

**Repository:** backend. **Step:** Later. **Milestone:** none. **Labels:** enhancement, area:api, area:ratings, needs-decision, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** "If we win 11 to 7, what happens to my rating?" The engine can answer, after a decision record like ADR 0146. See "My Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Write the decision record
- [ ] Ask the engine for the player's own change, from stored ratings
- [ ] Return only the caller's change

**Out of scope:**
- Other players' changes
- Rally scoring, until it is fitted

**Acceptance criteria:**
- [ ] Nothing is stored
- [ ] The answer says it is an estimate from demonstration ratings

**Privacy:** Every player must be visible to the caller, or the answer is the same 404 as an unknown code.

**Minimum data before it shows:** A rating for every player.

**Depends on:** openpickleball/backend#261

**Size:** M
~~~

### B18. Serve a player's season recap

**Repository:** backend. **Step:** Later. **Milestone:** none. **Labels:** enhancement, area:api, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** A year in review is worth sharing. OPEN's will be free. See "My Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Return matches, days played, best streak, close games, and rating change for one calendar year
- [ ] Return how often the player played with their most frequent partner

**Out of scope:**
- Comparing players

**Acceptance criteria:**
- [ ] A voided match leaves the recap
- [ ] A year under the minimum returns the sparse state

**Privacy:** Only the player's own signed-in, active Account gets an answer. Partner tokens and signed-out requests are refused, with tests. The shared version never names the partner.

**Minimum data before it shows:** 5 matches in the year.

**Depends on:** B6 (Serve a player's close games, points, streaks, and variety of play), B7 (Serve a player's matches per day for the activity calendar)

**Size:** M
~~~

### B19. Show where a player stands in their age band, division, or state

**Repository:** backend. **Step:** Later. **Milestone:** none. **Labels:** enhancement, area:ratings, area:security, needs-decision, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Players want to compare with people like them. Small groups make this risky. See "My Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Decide whether it is safe, in an ADR
- [ ] Return a wide band such as "top 25%", not an exact value

**Out of scope:**
- Metro areas

**Acceptance criteria:**
- [ ] The ADR covers what the band reveals about others

**Privacy:** The player must be counted in the group themselves.

**Minimum data before it shows:** 50 players in the group.

**Depends on:** B14 (Publish rating by age band and by division), B15 (Publish the number of rated players by US state)

**Size:** M
~~~

### B20. Publish play by time of day, and rating by age and division together

**Repository:** backend. **Step:** Later. **Milestone:** none. **Labels:** enhancement, area:matches, area:security, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Both need far more data. Few matches have a start time today. See "Community Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add a weekly table by local hour, from matches with a start time
- [ ] Add a monthly table of age band by division

**Out of scope:**
- Asking players for a start time

**Acceptance criteria:**
- [ ] The chart says what share of matches had a start time

**Privacy:** The answer holds published values only: no raw count, no player, and no hint of which group fell short. Sign-in is required, with `Cache-Control: no-store`.

**Minimum data before it shows:** 200 matches with a start time. 20 players in every cell.

**Depends on:** B14 (Publish rating by age band and by division)

**Size:** M
~~~

### B21. Find a fair way to measure improvement

**Repository:** backend. **Step:** Later. **Milestone:** none. **Labels:** area:ratings, type:spike, needs-evidence, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** The average rating stays near 3.5 by design, so "rating gained by months played" does not measure improvement. See "Where this differs from the brief" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Compare possible measures on synthetic data
- [ ] Recommend one, or recommend showing none

**Out of scope:**
- Building a chart

**Acceptance criteria:**
- [ ] The write-up shows each measure on players whose true skill is known

**Privacy:** Synthetic data only.

**Minimum data before it shows:** None.

**Depends on:** Nothing.

**Size:** M
~~~

### F1. Split the rating chart into shared chart parts

**Repository:** frontend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, code-quality, design, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** New charts need the same frame, axes, and tooltip the rating chart has. We keep our own SVG and add no library. See "Chart library" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Pull out the frame, axis, marks, tooltip, and keyboard focus
- [ ] Add bars
- [ ] Set chart colors from existing tokens, with no new color

**Out of scope:**
- New Insights
- Changing how the rating chart looks

**Acceptance criteria:**
- [ ] Every existing chart test passes unchanged
- [ ] Marks reach 3 to 1 contrast in both themes
- [ ] No dependency is added
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** Made-up players only, in mocks, tests, and screenshots.

**Minimum data before it shows:** None.

**Depends on:** Nothing.

**Size:** M
~~~

### F2. Add the summary, number table, and unlock states every chart uses

**Repository:** frontend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, accessibility, design, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Every chart needs a plain sentence, a table for people who can't see it, and a good look when there is little data. See "Data reality plan" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add a chart section with a summary and "See the numbers"
- [ ] Add empty and sparse states that say what unlocks the chart
- [ ] Add a "How this works" link

**Out of scope:**
- Individual charts

**Acceptance criteria:**
- [ ] The table and the chart come from the same values
- [ ] Community progress is shown only as the API sends it
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** Made-up players only, in mocks, tests, and screenshots.

**Minimum data before it shows:** None.

**Depends on:** F1 (Split the rating chart into shared chart parts)

**Size:** M
~~~

### F3. Show close games and points won on Insights

**Repository:** frontend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** These answer "Do I win the tight ones?" and "Am I winning more points?" See "Wireframes" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add a "How you play" section, following the Doubles and Singles switch
- [ ] Close games as a two-part bar
- [ ] Points won as dots with a rolling line

**Out of scope:**
- The word "clutch"
- Other players' Insights

**Acceptance criteria:**
- [ ] Loading, empty, sparse, full, and error states each have a test
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** The page needs sign-in. It shows only what the API sends and never works out a hidden value. Made-up players only, in mocks, tests, and screenshots.

**Minimum data before it shows:** 5 close games, and 5 matches for the trend.

**Depends on:** F2 (Add the summary, number table, and unlock states every chart uses), B6 (Serve a player's close games, points, streaks, and variety of play), openpickleball/frontend#655

**Size:** M
~~~

### F4. Show streaks, variety of play, and the format split

**Repository:** frontend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, good first issue, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Short, friendly facts that work after a few matches. See "Wireframes" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add streaks as a row of marks with letters
- [ ] Add how many partners and opponents, with a line on reliability
- [ ] Add singles beside doubles

**Out of scope:**
- Ranking partners

**Acceptance criteria:**
- [ ] Wins and losses differ by shape and letter, not only color
- [ ] Loading, empty, sparse, full, and error states each have a test
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** The page needs sign-in. It shows only what the API sends and never works out a hidden value. Made-up players only, in mocks, tests, and screenshots.

**Minimum data before it shows:** 3 matches.

**Depends on:** F2 (Add the summary, number table, and unlock states every chart uses), B6 (Serve a player's close games, points, streaks, and variety of play)

**Size:** S
~~~

### F5. Show an activity calendar

**Repository:** frontend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Players like to see the days they played, and it works from the first match. See "Wireframes" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add a calendar with a level for the number of matches
- [ ] Say the total days and the busiest day
- [ ] Show fewer months on a phone

**Out of scope:**
- Streak reminders or any pressure to play daily

**Acceptance criteria:**
- [ ] Levels can be told apart without color
- [ ] No sideways scrolling at 320 pixels
- [ ] Loading, empty, sparse, full, and error states each have a test
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** The page needs sign-in. It shows only what the API sends and never works out a hidden value. Made-up players only, in mocks, tests, and screenshots.

**Minimum data before it shows:** 1 match.

**Depends on:** F2 (Add the summary, number table, and unlock states every chart uses), B7 (Serve a player's matches per day for the activity calendar)

**Size:** M
~~~

### F6. Show reliability over time under the rating chart

**Repository:** frontend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, good first issue, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** A strip under the line shows when a rating went from New to Building to Reliable. See "Wireframes" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Draw the level the API sends with each change
- [ ] Add it to the tooltip and the table

**Out of scope:**
- A shaded range around the line. The engine has no tested range yet

**Acceptance criteria:**
- [ ] No reliability number is shown
- [ ] The words "accurate", "trust", and "confidence" do not appear
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** Made-up players only, in mocks, tests, and screenshots.

**Minimum data before it shows:** 1 rating change.

**Depends on:** F1 (Split the rating chart into shared chart parts)

**Size:** S
~~~

### F7. Add the Community page with the rating spread

**Repository:** frontend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Community stats get one page, linked from a player's own Insights. See "Page structure" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add the page, its link, and its breadcrumb trail
- [ ] Add the histogram with "You are here" from the player's own rating
- [ ] Show a player with no settled rating how to get one

**Out of scope:**
- A new tab in the bottom bar
- Simple view

**Acceptance criteria:**
- [ ] Signed-out visitors are sent to sign in
- [ ] The text says "OPEN players", never "pickleball players"
- [ ] One Demonstration label in the section
- [ ] Loading, empty, sparse, full, and error states each have a test
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** The page needs sign-in. It shows only what the API sends and never works out a hidden value. Made-up players only, in mocks, tests, and screenshots.

**Minimum data before it shows:** 50 players in the format.

**Depends on:** F2 (Add the summary, number table, and unlock states every chart uses), B4 (Publish how ratings are spread among OPEN players)

**Size:** M
~~~

### F8. Show growth, busiest days, and formats on the Community page

**Repository:** frontend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, good first issue, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Three plain bar charts that show OPEN is alive. See "Community Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add matches by month, by weekday, and by format

**Out of scope:**
- Time of day

**Acceptance criteria:**
- [ ] Rounded numbers are shown as "about" or "more than"
- [ ] Loading, empty, sparse, full, and error states each have a test
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** The page needs sign-in. It shows only what the API sends and never works out a hidden value.

**Minimum data before it shows:** 10 matches for growth, 100 for the others.

**Depends on:** F7 (Add the Community page with the rating spread), B3 (Publish weekly community stats about matches)

**Size:** S
~~~

### F9. Show how our predictions turned out

**Repository:** frontend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Let players check the engine for themselves, misses included. See "Wireframes" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add predicted chance against actual wins, with a diagonal line
- [ ] Explain how to read it in one sentence
- [ ] Mark small groups and state the limits
- [ ] Link the method and the report

**Out of scope:**
- Calling the engine accurate or proven

**Acceptance criteria:**
- [ ] The limits show without opening anything
- [ ] One Demonstration label in the section
- [ ] Loading, empty, sparse, full, and error states each have a test
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** The page needs sign-in. It shows only what the API sends and never works out a hidden value.

**Minimum data before it shows:** None at launch.

**Depends on:** F7 (Add the Community page with the rating spread), B5 (Serve how the published predictions turned out)

**Size:** M
~~~

### F10. Explain community stats in the app and in Privacy settings

**Repository:** frontend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, documentation, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Players are included until they opt out, so the way out must be easy to find and understand. See "Draft page for players" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add "How community stats work", linked from the Community page
- [ ] Say on the ranking, age, division, and place settings what turning each off does to community stats

**Out of scope:**
- A new setting

**Acceptance criteria:**
- [ ] The page says who is counted, how to opt out, and when it takes effect
- [ ] A player can reach the right setting in one tap from the page
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** Must be live before any chart about players.

**Minimum data before it shows:** None.

**Depends on:** B1 (Record the rules for community stats in an ADR)

**Size:** S
~~~

### F11. Publish a Privacy Policy version that covers Insights

**Repository:** frontend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** documentation, priority:p0.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** The policy lists the stats OPEN works out, and it says nothing about community stats. It has to change before either goes live. See "Privacy design" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Describe the new personal stats
- [ ] Describe community stats, who is counted, and how to opt out
- [ ] Say that match totals include every counted match
- [ ] Match `PRIVACY_POLICY_VERSION` in the backend in the same release

**Out of scope:**
- Changing who is counted

**Acceptance criteria:**
- [ ] The maintainer approves the text
- [ ] Players are told as the policy promises

**Privacy:** Blocks the release of every Insights issue, though building can start before it.

**Minimum data before it shows:** None.

**Depends on:** B1 (Record the rules for community stats in an ADR)

**Size:** S
~~~

### F12. Let players share a rating card

**Repository:** frontend. **Step:** Launch. **Milestone:** Insights v1. **Labels:** enhancement, design, priority:p1.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** A picture a player chooses to share brings other players to OPEN. See "Share cards" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Draw the picture in the browser: rating, format, reliability level, and "Demonstration rating"
- [ ] Show the exact picture before sharing
- [ ] Use the phone's share sheet, or save the picture
- [ ] Link to sign up

**Out of scope:**
- A public page or a picture made by the server
- Other cards

**Acceptance criteria:**
- [ ] Nothing leaves the device until the player taps Share
- [ ] The link carries no player code
- [ ] The card always has the reliability level and the Demonstration label
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** Opt-in each time. Never names another player. Not offered before 18.

**Minimum data before it shows:** 1 rating.

**Depends on:** Nothing.

**Size:** M
~~~

### F13. Show results compared with what was expected

**Repository:** frontend. **Step:** Next. **Milestone:** Insights v1. **Labels:** enhancement, status:blocked, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** "Did I beat my rating's prediction?" One dot for each match, above or below zero. See "My Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add the chart and its average
- [ ] Link each dot to its match

**Out of scope:**
- Working out an expected result in the app

**Acceptance criteria:**
- [ ] One Demonstration label in the section
- [ ] Loading, empty, sparse, full, and error states each have a test
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** The page needs sign-in. It shows only what the API sends and never works out a hidden value. Made-up players only, in mocks, tests, and screenshots.

**Minimum data before it shows:** 5 predicted matches.

**Depends on:** F2 (Add the summary, number table, and unlock states every chart uses), openpickleball/backend#55

**Size:** M
~~~

### F14. Show upsets, best wins, and results against stronger teams

**Repository:** frontend. **Step:** Next. **Milestone:** Insights v1. **Labels:** enhancement, status:blocked, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** The matches players most want to remember. See "My Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] List upsets for and against, with the chance before the match
- [ ] List best wins
- [ ] Add bars by rating gap

**Out of scope:**
- Other players' Insights

**Acceptance criteria:**
- [ ] Losses are worded kindly
- [ ] Loading, empty, sparse, full, and error states each have a test
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** The page needs sign-in. It shows only what the API sends and never works out a hidden value. Made-up players only, in mocks, tests, and screenshots.

**Minimum data before it shows:** 1 upset, 3 wins, and 5 matches in a rating gap group.

**Depends on:** F2 (Add the summary, number table, and unlock states every chart uses), B12 (Serve upsets, best wins, and results by opponent strength)

**Size:** M
~~~

### F15. Show partner results compared with what was expected

**Repository:** frontend. **Step:** Next. **Milestone:** Insights v1. **Labels:** enhancement, status:blocked, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Shows which partnerships do better than their ratings suggest. See "My Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add the value to the Partners page, best first

**Out of scope:**
- A worst partner list, or any blame

**Acceptance criteria:**
- [ ] Shows only on the player's own page
- [ ] Loading, empty, sparse, full, and error states each have a test
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** The page needs sign-in. It shows only what the API sends and never works out a hidden value. Made-up players only, in mocks, tests, and screenshots.

**Minimum data before it shows:** 5 matches together.

**Depends on:** F2 (Add the summary, number table, and unlock states every chart uses), B13 (Show partner results compared with what was expected)

**Size:** S
~~~

### F16. Show rating by age band and by division

**Repository:** frontend. **Step:** Next. **Milestone:** Insights v1. **Labels:** enhancement, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Two of the charts players ask for most. See "Community Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add a median and middle half for each group
- [ ] Label divisions as "Men's division" and "Women's division"
- [ ] Say that players who hide the detail are left out

**Out of scope:**
- Both at once

**Acceptance criteria:**
- [ ] Merged bands read correctly
- [ ] The text does not say that age or division causes a rating
- [ ] Loading, empty, sparse, full, and error states each have a test
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** The page needs sign-in. It shows only what the API sends and never works out a hidden value.

**Minimum data before it shows:** 20 players in every group shown.

**Depends on:** F7 (Add the Community page with the rating spread), B14 (Publish rating by age band and by division)

**Size:** M
~~~

### F17. Show where OPEN is active on a map of states

**Repository:** frontend. **Step:** Next. **Milestone:** Insights v1. **Labels:** enhancement, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** A grid of state tiles is easy to tap and needs no map library. See "Community Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add a tile for each state, with a size range
- [ ] Add the same data as a list

**Out of scope:**
- Comparing ratings between states

**Acceptance criteria:**
- [ ] States with too few players look the same as states with none
- [ ] Loading, empty, sparse, full, and error states each have a test
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** The page needs sign-in. It shows only what the API sends and never works out a hidden value.

**Minimum data before it shows:** 20 players in each of 3 states.

**Depends on:** F7 (Add the Community page with the rating spread), B15 (Publish the number of rated players by US state)

**Size:** M
~~~

### F18. Show live prediction results and the upset rate

**Repository:** frontend. **Step:** Next. **Milestone:** Insights v1. **Labels:** enhancement, status:blocked, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Adds OPEN's own matches to the predictions chart. See "Community Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Show live results beside the published evaluation
- [ ] Add how often the underdog wins

**Out of scope:**
- Hiding a poor result

**Acceptance criteria:**
- [ ] The engine version and match count are shown
- [ ] Loading, empty, sparse, full, and error states each have a test
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** The page needs sign-in. It shows only what the API sends and never works out a hidden value.

**Minimum data before it shows:** 200 predicted matches, and 20 in each group.

**Depends on:** F9 (Show how our predictions turned out), B16 (Publish live prediction results and the upset rate)

**Size:** S
~~~

### F19. Let a player check their chance in a match

**Repository:** frontend. **Step:** Next. **Milestone:** Insights v1. **Labels:** enhancement, status:blocked, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** "What are our odds?" uses the prediction operation in ADR 0146. See "My Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Pick a partner and opponents
- [ ] Show one percentage, with each player's rating and reliability level

**Out of scope:**
- Matches the player isn't in
- Betting language

**Acceptance criteria:**
- [ ] A player with no rating gets a clear message
- [ ] The answer is called an estimate
- [ ] Loading, empty, sparse, full, and error states each have a test
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** The page needs sign-in. It shows only what the API sends and never works out a hidden value. Made-up players only, in mocks, tests, and screenshots.

**Minimum data before it shows:** A rating for every player.

**Depends on:** openpickleball/backend#261

**Size:** M
~~~

### F20. Add share cards for close games and streaks

**Repository:** frontend. **Step:** Next. **Milestone:** Insights v1. **Labels:** enhancement, design, good first issue, priority:p2.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** More things worth sharing, built on the rating card. See "Share cards" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add both cards

**Out of scope:**
- Season recap

**Acceptance criteria:**
- [ ] The same preview and share steps as the rating card
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** Opt-in each time. Never names another player. Not offered before 18.

**Minimum data before it shows:** 5 close games, or a streak of 3.

**Depends on:** F3 (Show close games and points won on Insights), F4 (Show streaks, variety of play, and the format split), F12 (Let players share a rating card)

**Size:** S
~~~

### F21. Show how a score would move a rating

**Repository:** frontend. **Step:** Later. **Milestone:** none. **Labels:** enhancement, status:blocked, priority:p3.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** Pick a score and see the change. See "My Insights" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add a score picker to the match chance page
- [ ] Show the player's own change

**Out of scope:**
- Other players' changes

**Acceptance criteria:**
- [ ] The answer is called an estimate
- [ ] Loading, empty, sparse, full, and error states each have a test
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** The page needs sign-in. It shows only what the API sends and never works out a hidden value.

**Minimum data before it shows:** A rating for every player.

**Depends on:** F19 (Let a player check their chance in a match), B17 (Simulate how a score would move a rating)

**Size:** M
~~~

### F22. Show and share a season recap

**Repository:** frontend. **Step:** Later. **Milestone:** none. **Labels:** enhancement, design, status:blocked, priority:p3.

~~~markdown
**Part of:** Epic: Insights tab (EPIC)

**Context:** A free year in review, as a set of cards. See "Share cards" in the [Insights plan](03-proposal.md).

**Scope:**
- [ ] Add the recap page
- [ ] Let the player choose which cards to share

**Out of scope:**
- Comparing players

**Acceptance criteria:**
- [ ] The shared cards say "your most frequent partner", with no name
- [ ] Loading, empty, sparse, full, and error states each have a test
- [ ] Works in both themes, at 320, 375, and 1280 pixels, by keyboard, and with a screen reader

**Privacy:** Opt-in for each card. Never names another player. Not offered before 18.

**Minimum data before it shows:** 5 matches in the year.

**Depends on:** F12 (Let players share a rating card), B18 (Serve a player's season recap)

**Size:** M
~~~
