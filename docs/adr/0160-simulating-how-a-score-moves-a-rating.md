# 0160. Simulating how a score would move a rating

- Status: Accepted
- Date: 2026-12-25
- Amended by: [ADR 0174](0174-finished-features-have-no-switch.md) (2026-12-28, #900: `RATING_SIMULATIONS_ENABLED` is gone and simulations are always on)
- Amended by: [ADR 0170](0170-shown-ratings-never-below-2.md) (#863: a change on a rating from parameter set `v2` on is the difference of two shown ratings, not the engine's `delta`)

This answers issue #736. The feature is built and off by default (see As built). A player asks "if we win 11 to 7, what happens to my rating?" and sees their own change.

**Engine 1.1.0, the version OPEN pins ([ADR 0161](0161-adopt-engine-1-1-0.md)), can do this**, but only from its whole saved state. It cannot do it the light way match predictions work ([ADR 0146](0146-match-prediction.md)).

## What the owner chose

The project owner accepted all five recommendations on 2026-12-25. The table is as they read it. OPEN moved to engine 1.1.0 the same day, and everything here was checked again on it: choice 1 now means 1.1.0, and no recommendation changes.

| Choice | Recommendation | What another answer means |
| --- | --- | --- |
| 1. Build it on engine 1.0.0, or wait for a new engine function? | Build it on 1.0.0, using the saved engine state | Waiting makes each request cheap at any size, but needs engine work and a release |
| 2. Show it when a win would lower the rating? | Yes, with a sentence that says why | Hiding it would mislead. If players should not see it, do not build the feature |
| 3. How do we know what kind of match it is? | The player says, every time | Assuming one kind can be wrong by 2.5 times, and by more when the same teams report several matches themselves |
| 4. Offer it for singles? | Yes, with the same warning as predictions | Doubles only, until singles matches have been checked |
| 5. When does it turn on? | After match predictions are on, and a published Privacy Policy describes it | Sooner is not possible without the policy text |

Choice 2 matters most.

## Context

The engine moves a rating by comparing the share of points a team won with the share it expected. Each player then moves by their own amount, which depends on their rating deviation (RD): how unsure the engine still is about them. A new player moves about five times as far as a settled one for the same score.

So a simulation needs the caller's true RD. A prediction does not: it reads only ratings.

### What we tried on engine 1.1.0

Made-up players only. `apps/ratings/tests/test_rating_simulation_engine.py` checks each row below, and the signs and order of the example scores further down. The figures come from its made-up matches. The timings, and the hand-written state, were tried by hand.

| Way to ask the engine | Result |
| --- | --- |
| Load the saved state (`from_snapshot`), then `record` the made-up match on that copy | **Works.** Exactly the change the real match then makes |
| A small engine with only the match's players, as predictions use (`add_player`) | **Wrong answer.** A seeded player must have a new player's RD, so a settled player's change came out as 0.095 instead of 0.019 |
| The same, with the player's true RD | Refused (`InvalidSeedError`) |
| The saved state cut down to the match's players | Refused (`SnapshotError`), because they have met players who were cut |

A saved state written by hand from our stored ratings did load, but only with values OPEN does not store and would have to make up. The engine's checks exist to stop that, so we rule it out.

**What the engine would need for the light way:** a public function that takes one match and the state of only its players (rating, RD, and the date of that RD), changes nothing, and returns each player's change. For self-reported matches it also needs the dates of earlier ones between the same two teams. Engine 1.1.0 does not have it. Its new `replay_with_updates` gives each match's changes, but only by replaying every match. #703 already plans something close: "Rate a match from only its players' state".

### What a player would see

Two clear favorites, settled, both rated 3.81, play a pair rated 3.19 in a league match to 11:

| Score | Each favorite's change |
| --- | --- |
| Win 11-0 | up 0.019 |
| Win 11-3 | down 0.002 |
| Win 11-7 | down 0.019 |
| Win 11-9 | down 0.025 |
| Lose 9-11 | down 0.035 |

This is how parameter set `v1` works: only the share of points counts, not who won. The app already shows such a change after a match ([ADR 0101](0101-rating-change-on-my-matches.md)). The simulator would show it before one.

## Decision

### 1. Which engine state

Use the stored `EngineSnapshot`. `engine_adapter` loads it into a new engine, records the made-up match on that copy, and returns only the caller's change. The copy is thrown away. The engine does all the math (hard rule 2).

ADR 0146 rejected the snapshot for predictions because of its cost. Here nothing smaller gives a right answer. The cost, for 5,000 players and 25,000 mixed doubles matches on a development computer, database time left out: 24 MB of JSON, half a second to a second depending on how busy the computer was, and about 115 MB of memory for each request. Engine 1.0.0 took about as long. The cost is far lower today, and grows with OPEN. So:

- The feature has its own throttle, tighter than the usual one per Account.
- #703, which replaces the snapshot, starts at about 5,000 players. The simulation must move to the engine function it adds. Until then it is a second reader of the snapshot that #703 has to know about.

*Alternative: wait for the engine function. It is the better design in the end, and the right choice if the owner does not want this feature soon.*

### 2. When a win would lower the rating

Show the change as it is, with plain words: "Your rating follows the share of points you win. You were expected to win by more, so this win would lower it."

*The risk: a player may avoid weaker opponents.* But the same thing already shows after a match, and hiding it here would be dishonest. *Alternatives: hide the number for a win that lowers a rating (misleading), or drop the feature.*

### 3. What a player can ask

- **The operation.** A `GET` for signed-in Accounts only, apart from the prediction. It takes the same two teams of OPEN Codes, with the caller in one of them.
- **Finished games.** One score for each game, best of 1, 3, or 5, to 11, 15, or 21, win by 1 or 2, under the rules for a recorded match. No score cap, as for predictions.
- **The kind of match is required:** tournament, league, verified recreational, or self-reported. A tournament match counts 2.5 times as much as a self-reported one. For a self-reported match we assume both teams confirm it. The engine then also counts earlier ones between the same two teams in the last 90 days: each halves the next change, and after four a new one does not count. The answer says so instead of giving a change.
- **Side-out scoring only.** Rally waits until a published parameter set is fitted on it (out of scope in #736).
- **Singles or doubles.** Doubles means the overall doubles rating. A mixed, men's, or women's match changes that rating by the same amount as the same score in plain doubles, so we need not ask, and the answer shows no gender division. This holds for repeated self-reported matches too: the engine counts them across all doubles together.
- **Singles** carries a warning: the parameters were fitted on doubles matches and have not been checked on singles.
- **The date** is today (UTC), or the date of a player's last match if that is later.

### 4. Who it answers about

- **Every player must be visible to the caller, or the whole request gets the same 404 as an unknown code.** The checks, and their order, are the prediction's: no rating is read and no engine state is loaded before the 404. This matters as much here. The change, the scores, and the public engine rules let someone work out a hidden player's rating.
- **Only the caller's change is returned,** as #736 asks. This is a limit on purpose, not secrecy: reliability and past changes are already visible.
- **A player with no rating in the format** means no change is given, and the answer says who has none.
- **Players aged 13 to 17** are treated like adults, as in ADR 0146. No age is read.
- **Partner Applications** may not use it.

### 5. What the answer says

- **The caller's change, as the engine gives it.** The match list already shows that number after a real match. The app decides how many decimals to show.
- **Plain words:** an estimate from demonstration ratings, not a promise. It also carries `demonstration: true`, and is provisional when any rating used is.
- **Why it can differ from the real change.** Any match rated first changes the starting point, and a later replay can too.

### 6. Storage and errors

- **Nothing is stored** about who asked, about whom, or the score. The snapshot row is read without a lock and never saved. `Cache-Control: no-store`.
- **Between an engine upgrade and the recompute**, the answer is the prediction's fixed 503. The stored ratings still name the old engine, and the new engine refuses a state the old one saved (`SnapshotError`). The first full replay moves both at once, and the simulation then works again. That replay is the recompute, the one a newly confirmed match asks for, or the weekly one (ADR 0161). A parameter change also gives the 503 until a full replay has run.
- **The same 503** is the answer when the saved state is missing, does not load for another reason, or lacks a rated player.

## Privacy Policy

No new personal data is collected. Before this turns on, a published version should say something like: "OPEN can estimate how a score would change your own rating. It doesn't store the estimate." It can go out with other policy changes.

## Consequences

- The feature can be built with no engine change. It will be off by default behind its own setting, like predictions. openpickleball/frontend#806 waits for it.
- The caller learns nothing about another player that they could not already look up.
- Tests cover the engine behavior this decision rests on. If one fails after an engine upgrade, read this record again.
- This record must be reviewed if a rating can be hidden again, if #703 replaces the snapshot, or if `win_weight`, which would make winning itself count, is no longer 0.

## Alternatives considered

- **Use the small engine and accept the error.** It overstates a settled player's change about five times over.
- **Correct the small engine's answer in the backend.** That is rating math, which belongs in the engine (hard rule 2).
- **Keep the loaded state in each web worker.** It saves time but holds the memory all day, and goes stale after every match. Worth another look only if the feature is slow in practice.
- **Work out a table of scores ahead of time.** It would store estimates, which #736 rules out, and go stale after every match.
- **Return everyone's change.** Out of scope in #736, and the question is about the caller's own rating.

## As built

- The operation is `get_rating_simulation`, `GET /api/v1/me/rating-simulation`, tag `ratings`, on `apps.ratings.api.me_router`. The service is `apps/ratings/simulations.py`; the engine call is `engine_adapter.simulate_change`. The checks on the teams, the players, and the stored ratings are the prediction's own functions.
- The query parameters are the prediction's, plus two required ones: `match_type`, and `games`, one for each game with the caller's points first (`games=11-7`). `validate_match` checks the score, so the rules are the ones for a recorded match.
- The answer carries `outcome` (`estimated`, `unrated`, `repeat_limit`, or `not_counted`), `change`, `explanation`, `unrated`, `provisional`, `demonstration`, `note`, and the format, match type, game format, and scores that were asked about. It does not repeat the two teams. The date used is left out, because it can be another player's last match date.
- **The sentence about a win that lowers a rating changed.** It says "You were expected to win a larger share" in place of "win by more". In a best of 3, a team can win with fewer than half of the points, and may never have been the favorite.
- **One simulation runs at a time,** across every web process. Another request meanwhile gets the 503 at once and does not wait. The throttle limits one Account, but not many Accounts asking together. The 503 has its own fixed text, in place of the prediction's.
- The throttle is `API_RATING_SIMULATION_THROTTLE_PER_MINUTE` (10) and `API_RATING_SIMULATION_THROTTLE_PER_DAY` (100), for each Account. A request that gets the 503 counts too.
- The setting is `RATING_SIMULATIONS_ENABLED`. Unset, it is on with DEBUG on, and off otherwise. It is off in tests. While it is off, every request gets the same 404. Turn it on in production only after match predictions are on and a published Privacy Policy describes simulations.
- **Measured on the running server,** at 5,000 players and 25,000 mixed doubles matches on a development computer: 27 MB of JSON, about 0.7 seconds for each request, and about 185 MB more memory in the web worker while it ran. Two workers together reached 551 MB. Production's web instance has 512 MB, so the simulation has to move to the function #703 adds, or be turned off, before OPEN is that large.
