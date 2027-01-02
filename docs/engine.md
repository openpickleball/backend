# The rating engine

All rating math comes from the engine, a separate repository
([openpickleball/engine](https://github.com/openpickleball/engine)). The
backend installs it as a package and calls it. It never copies or reimplements
the math (hard rule 2 in `CLAUDE.md`).

## The pin

The engine is installed from PyPI
([openpickleball-engine](https://pypi.org/project/openpickleball-engine/)),
pinned to one exact version from the default index (ADR 0095, which replaces
decision Q4's git pin in issue #1). Never install it from a git tag or from
TestPyPI. `pyproject.toml` names the version:

```toml
"openpickleball-engine==1.2.0",
```

Since version 1.1.0, a player with only self-reported matches stays below 60
reliability, however many they play. 60 or more needs at least 3 tournament,
league, or rec verified matches in the same rating format (ADR 0161). The
engine applies this rule, never the backend.

`uv.lock` records the PyPI source and the sha256 hash of each artifact, the
wheel and the sdist, so `uv sync` refuses a file that does not match. The
distribution is `openpickleball-engine`. The import name is `open_engine`.

`apps/ratings/engine_adapter.py` is the only application module that imports
`open_engine` (tests aside, and a test checks it). Other code goes through that
module.

## The adapter

The adapter converts backend records to engine inputs and engine results to
plain data. It does no rating math.

- `to_engine_match(match)` converts one saved Match. `counted_engine_matches()`
  converts every Match that counts (`Match.objects.counted()`) in a fixed
  number of queries.
- The `match_id` is the Match's OPEN Code, and each player id is the Player's
  OPEN Code.
- The match type is stored on each Match when it is recorded (ADR 0035).
  `confirmed_by` and the stored rating format follow ADR 0024.
- Every stored value goes through an explicit table. A value the table does not
  know raises `EngineMappingError`, which names the field.
- `load_config()` loads the published parameter set that
  `OPEN_ENGINE_PARAMETER_SET` in `config/settings.py` names (`v2`, ADR 0178).
  It is a fixed value in code, not an environment variable, because a new set
  needs a full replay.
- `replay_interval_days()` reads the loaded config's `replay_interval_days`
  (7 in `v2`), the engine's published replay schedule. The daily
  `decay_reliability` task asks for a scheduled replay when the most recently
  created replay is that old, so inactive players' reliability moves forward
  (ADR 0060).
- `rating_update()`, `replay_provenance()`, and `rating_summary()` turn an
  engine `MatchResult`, `ReplayInfo`, and `PlayerSummary` into plain
  dataclasses. `replay_provenance()` adds the installed engine version (hard
  rule 4). `rating_summary()` leaves out the engine's imported reliability,
  since OPEN takes no external rating (hard rule 5, ADR 0150), and
  `apps.ratings.services` stores its values (ADR 0025).
- `reliability_path()` turns the engine's `ReliabilityPath`, its estimate of
  what would raise a player's reliability, into a plain dataclass inside each
  `RatingSummary` (#567, ADR 0163). Both come from the engine at the same
  reference date. It leaves out `contacts_for_full_variety`, which OPEN does
  not store.
- `run_replay()` replays the whole ledger with the engine's
  `replay_with_updates` (#55, ADR 0162). It returns the ratings and the
  snapshot `replay` would give, plus what the engine reported for each match
  that counted: `match_update_values()` turns each `MatchUpdate` into a plain
  dataclass. `record_live()` gives the same values for one live match, through
  the engine's public calls. A test compares the two, so an upgrade that
  changes one of them fails it.
- `win_prediction_groups()` groups chances and results with the engine's
  `group_win_predictions` (#735, ADR 0164), for the live predictions and the
  upset rate. It returns plain values, and leaves out a group with no match.
- `predict_match_win()` answers a match prediction (#261, ADR 0146). It
  builds an empty engine, adds only the players in the match, each a
  provisional seed of their stored rating, and returns the engine's own win
  probability. It never loads the engine snapshot. A test checks that a full
  engine gives the same answer for the same ratings, so an upgrade that
  changes this fails it.
- `simulate_change()` answers a score simulation (#736, ADR 0160). It loads the
  engine snapshot into a new engine, records the made-up match there, and
  returns one player's change, with that player's rating before and after it.
  Nothing is saved. If a test in
  `test_rating_simulation_engine.py` fails after an upgrade, read ADR 0160
  again.
- `shown_rating()` calls the engine's function of the same name, which gives
  the rating to send for a stored one (#863, ADR 0170). Only
  `apps/ratings/shown.py` calls it.

## Shown ratings

Parameter set `v2`, the one OPEN uses, can give a rating below 2.0. OPEN stores
it as it is and sends the engine's shown rating instead, which is never below 2.0. The engine
explains it under
["The shown rating"](https://github.com/openpickleball/engine/blob/v1.2.0/docs/model.md#the-shown-rating).

- `apps/ratings/shown.py` gives every rating and every change that OPEN sends.
- The parameter set stored with each rating decides. A `v1` rating is sent as
  it is stored.
- A `v1` rating and a `v2` one are in different units. OPEN never compares
  them or sends a change between the two: a recap, a webhook, and an email that
  span the change leave out the old one. A rating history lists both, one after
  another, and does not name the set. ADR 0178 has this and the other limits.
- A later engine release that changes what `shown_rating` returns would move
  the numbers people see with no replay. That needs a decision and a record of
  its own (ADR 0170).

## New players and their opponents

A new player's rating is uncertain. This is what engine 1.2.0 does with a
match between a new player and an established one (issue #51):

- **The result counts the same.** It counts as much as one against an
  established player with the same rating. It is neither discounted nor
  enlarged because an opponent or a partner is new.
- **Each player moves by their own uncertainty.** In the same match, a new
  player's rating moves far and an established player's moves little. The
  established player's change is exactly what it would be if the new player
  had the same rating and a long record.
- **The other players' ratings do matter.** The engine judges a result
  against the ratings each side holds. A new player starts at the default
  rating, 3.0 in `v2`, so the first opponents of a strong newcomer are judged as if they
  had played someone at the default.
- **A replay does not look back.** It takes the matches in date order and
  uses the ratings held at each match. It does not judge an early match again
  from what later matches show about the new player.

This section says "new player", not "provisional", because that word has one
other meaning here: a rating from a live update between replays (the API's
`provisional` field). OPEN's own rating card and emails do not use the word,
and the API tells apps not to show it to players (ADR 0167).

In the engine's code, the step is in
[`_apply_update`](https://github.com/openpickleball/engine/blob/v1.2.0/src/open_engine/_engine.py#L1401)
and the uncertainty it reads is in
[`player_k`](https://github.com/openpickleball/engine/blob/v1.2.0/src/open_engine/_math.py#L214).
The model document says the same under
["K"](https://github.com/openpickleball/engine/blob/v1.2.0/docs/model.md#k).
[openpickleball/engine#14](https://github.com/openpickleball/engine/issues/14)
is where this came from: before it, a new opponent made an established player
move more.

`apps/ratings/tests/test_uncertain_opponents.py` checks the first three
points against the installed engine (for the third, that an opponent's rating
changes the step), so an upgrade that changes them fails it. Whether new
players need more than this is still open in issue #51.

## The rating spec version

`OPEN_RATING_SPEC_VERSION` in `config/settings.py` names the
openpickleball/rating-spec tag the ratings follow. It is `pilot-1`, a
[pilot spec](https://github.com/openpickleball/rating-spec/tree/main/pilot),
which is not an official version (ADR 0181). Every rating state, history row,
and replay stores a spec version, by default this one (ADR 0025).

A pilot spec names one engine version, one parameter set, which matches count,
and the shown rating. So each of these needs the next pilot spec: an engine
upgrade, a new parameter set, a change to which matches count, and a change to
the shown rating.

1. Publish it in rating-spec, and make its tag.
2. Add it to `PUBLISHED_SPECS` in `scripts/check_rating_spec.py`, with its
   tag's commit and the engine version, parameter set, and parameter
   fingerprint its file names. Change the setting in the same pull request as
   the method.
3. Deploy, then run the recompute (`recompute_ratings`, below).

When the governing board approves an official version, change the setting to
that version in the same way.

Two checks help keep this true. Neither sees a change to which matches count or
to the shown rating when the engine and the set stay the same, so the author
and the reviewer must look for one:

- The test suite fails when the setting is not in `PUBLISHED_SPECS`, or when
  the installed engine, the parameter set, or its fingerprint is not the one
  that spec names.
- `python3 scripts/check_rating_spec.py` fails when a recorded spec has no tag
  in rating-spec, or the tag names another commit. CI runs it every day, on
  every push to `main`, and when the script changes. It is not a required
  check, because it depends on another repository.

## The engine version

`apps.ratings.engine_adapter.engine_version()` returns the installed engine's
version, such as `1.2.0`:

```bash
uv run python manage.py shell -c "from apps.ratings.engine_adapter import engine_version; print(engine_version())"
```

The public rating status (`GET /api/v1/status/ratings`, ADR 0069) reports it
as `engine_version` (ADR 0096).

The tests in `apps/ratings/tests/test_engine_adapter.py` check that the
version in `pyproject.toml` (an exact `==` pin), the version in `uv.lock` (from
PyPI, with hashes), and the installed version agree. A
stale lock is caught earlier: CI's `uv sync --locked` fails when `uv.lock` does
not match `pyproject.toml`, and so does `uv lock --check`.

The dependency audit (`scripts/audit_dependencies.py`, see CONTRIBUTING.md)
fails unless every package in `uv.lock`, the engine included, comes from PyPI
(the PyPI index as its source, and every file on PyPI's file host), and
pip-audit checks the engine like any other package. Dependabot is set to
leave it alone (`.github/dependabot.yml`): follow the steps below.

## Upgrading the engine

1. Read the engine's `CHANGELOG.md` for every version between the current
   version and the new one. Note each breaking change, each changed default,
   and each new or changed parameter set. If the release publishes a new set,
   decide whether `OPEN_ENGINE_PARAMETER_SET` moves to it (a full replay follows).
   A new set can change `replay_interval_days`, and with it how often the
   scheduled replay for reliability decay runs (ADR 0060).
   If the set has other units, also look at everything that ADR 0178 lists
   under "Consequences", such as the rating gap groups.
2. Check that the PyPI release is the engine's tagged release before you
   install it. Each artifact on PyPI carries a publish attestation from the
   engine's release workflow; verify both against the engine repository:

   ```bash
   uvx pypi-attestations verify pypi --repository https://github.com/openpickleball/engine pypi:openpickleball_engine-X.Y.Z-py3-none-any.whl
   uvx pypi-attestations verify pypi --repository https://github.com/openpickleball/engine pypi:openpickleball_engine-X.Y.Z.tar.gz
   ```

   Then check that the attestation's commit (the signing certificate's source
   repository digest) is the commit the `vX.Y.Z` tag names. Comparing the
   wheel's `open_engine/` with the tag's `src/open_engine/` is a further check.
3. Bump the pin with uv. Never edit `pyproject.toml` or `uv.lock` by hand:

   ```bash
   uv add "openpickleball-engine==X.Y.Z"
   ```

   Keep the exact `==` pin, so each new release is a deliberate upgrade. Check
   that `uv.lock` names the new version, from `https://pypi.org/simple`, with
   the hashes PyPI lists, and update `EXPECTED_ENGINE_VERSION` in
   `apps/ratings/tests/test_engine_adapter.py`.
   Also publish the next pilot spec and record it (see "The rating spec
   version" above). Until then the test suite fails.
4. Run the full test suite (`uv run pytest -n auto`) and fix what the new
   version breaks in the adapter, never by copying engine code.
5. Run the backtest once under each version, each in its own environment.
   Score the same ledger matches with the engine's evaluation (`evaluate`),
   then compare the two reports. A change that makes predictions worse needs
   a reason before it ships. The backend has no backtest command yet.
6. Open one pull request with the bump, the changelog notes from step 1, what
   you checked in step 2, and the backtest result.
7. Once it is merged and deployed, follow "Between the deploy and the
   recompute" below, so every published rating comes from it (hard rule 3).

## Between the deploy and the recompute

The engine puts its own version in the config version. So after every engine
release, the stored ratings and the stored snapshot belong to the old release
until a full replay runs (ADR 0161). The same is true after a change of
`OPEN_ENGINE_PARAMETER_SET`, with or without a new engine release: read "the
old release" below as "the old set". Until then:

- Stored ratings and reliability stay the old release's values. So does each
  rating's reliability path (ADR 0163), whose `engine_version` names the old
  release.
- Match predictions (ADR 0146) and score simulations (ADR 0160) answer 503.
- The stored match updates (`ratings.MatchUpdate`, ADR 0162) stay the old
  release's too, and so is every answer that reads them, such as the rating
  change on a player's own matches (ADR 0166), a player's results against what their rating
  predicted, their highlights, and their match map. They match the ratings beside them.
- A match that is confirmed changes no rating by itself. It asks for a full
  replay, which starts about a minute later (`RATING_REPLAY_DELAY_SECONDS`)
  and moves every rating to the new engine in one transaction. Until then, the
  match shows no rating change, and after it only its own players see one, each
  their own (ADR 0166). No rating change email
  goes out for it either, or for any other match that replay is the first to
  rate, unless it gives the player a first rating.
- After a change of parameter set, one kind of match does not wait: when no
  player in it has a stored rating from the old set in a rating format the match
  updates, it is rated at once, under the new set, as any live update is. "What
  can mix two parameter sets" below says what follows.
- The weekly scheduled replay moves every rating too, if no match comes first.
- Once the ratings have moved, a player's group standing (ADR 0168) says
  `unavailable` until the next monthly release of the community charts, because
  the released chart is from the old version or the old set. That is not a
  fault.

The recompute moves every rating without waiting for a match. Run it by hand:

1. Deploy the release that holds the new pin. Wait until the deployment is
   Active, so no process with the old engine still runs.
2. Open `GET /api/v1/status/ratings`. `engine_version` must name the new
   version. If `last_replay_config_version` still names the old one, or is
   null (no replay has run yet), go on. If it names the new one, a replay
   already moved every rating to the new engine. You are done only if the
   release did not change the parameter set or the spec version. The status
   does not show whether the ratings moved to either. It never names the set:
   both versions above are the engine's, and they stay the same when only the
   set or the spec version changes. Its `spec_version` is the setting, not what
   the stored ratings hold. "Which set the ratings are from" below shows the
   set. For a new spec version, go on: the dry run counts a rating stored under
   the old one as changed.
3. From a console on the `worker` component, run the dry run:

   `python manage.py recompute_ratings --dry-run --verbosity 2`

   Expect every rating under "changed", because the engine version is stored
   with each one. Created and removed should be 0. If they are not, find out
   why before you go on: read the engine's changelog, and look for a match
   that was confirmed, voided, or held since the last replay. In the move to
   1.1.0, removed can be above 0: the same two teams now share one limit
   across the doubles formats, so a player loses a category rating when every
   match behind it is over that limit.
   If the ledger has no counted match, every number is 0. Run step 4 anyway.
4. Run the recompute:

   `python manage.py recompute_ratings`
5. Run the dry run again. Every rating is now under "unchanged". A rating
   still counts as changed if a match was rated since step 4, or if the date
   in UTC is a new one, because each rating stores its replay's date.
6. Open the status again. The recompute worked when
   `last_replay_config_version` names the new version. Match predictions and
   score simulations answer again too.

Each rating gets one history row and one Audit Event from the first replay.
No rating change email goes out for a rating the player already had (ADR
0145). A `rating.updated` webhook goes out only where a value it shows changed. After a
change of parameter set, that is nearly every singles and doubles rating of a
linked player, each with a null `old_rating` (ADR 0178). The spec version is
one of those values. So the first replay under a new spec name sends one for
every singles and doubles rating of every linked player, even when no number
changed (ADR 0181).

Running the recompute again is safe. If you go back to the old release, the
same gap opens the other way, so run these steps on it too. Going back from
1.1.0, created can be above 0 in the dry run: the category ratings that the
shared limit removed come back.

### What can mix two parameter sets

After a change of `OPEN_ENGINE_PARAMETER_SET`, a match that is rated at once
gives its players ratings under the new set, while the others are still on the
old one. Until the recompute:

- **An answer that reads current ratings can hold both.** That is any list,
  order, or average over several players, and one player's ratings in several
  formats. Only the data export names the set. Percentiles and the community rating charts
  are the exception: they leave out provisional ratings, and a live update makes
  a rating provisional.
- **One player's matches in one format are never from both,** because a player
  with a rating from the old set waits for the replay. But the highlights put
  matches rated under the old set into rating gap groups by the new set's steps.

The recompute clears all of it. What reads the rating history can still hold
both after it, because history rows stay.

### Which set the ratings are from

From a console on the `worker` component. This only reads, and it names no
player:

```bash
python manage.py shell -v 0 -c "from apps.ratings.models import RatingReplay, RatingState; print(RatingReplay.objects.order_by('-pk').values_list('params_version', 'parameter_fingerprint', 'config_version', 'matches_counted').first()); print(sorted(set(RatingState.objects.values_list('params_version', 'engine_version'))))"
```

The first line is the newest replay: its parameter set, the set's fingerprint,
the engine version, and how many matches it counted. It is `None` when no
replay ever ran. The second line lists each pair of parameter set and engine
version that a stored rating has. It is `[]` when no rating is stored.

### The release with parameter set `v2`

One release holds engine 1.2.0, the shown ratings (#863), and parameter set
`v2` (#881). It needs one recompute, not two. Do all of this before the pilot
opens and before any match counts in production. Rating history is append-only,
so a `v1` row would stay for good (ADR 0178).

1. Deploy the release. Wait until the deployment is Active, so no process with
   the old engine still runs.
2. Open `GET /api/v1/status/ratings`. `engine_version` must be `1.2.0`, and
   `spec_version` must be `pilot-1`. If `spec_version` is another value, stop.
   Do not run the recompute, because it would store the old name for good (ADR
   0181).
   `last_rating_update_at` is null, because no rating has been stored under
   `v2` yet. If it has a time, a match or a replay came first. Go on anyway.
   `status` can say `delayed` until step 4 when matches have counted.
3. From a console on the `worker` component, run the dry run:

   `python manage.py recompute_ratings --dry-run --verbosity 2`

   - **No match has counted** (so on 2026-12-29): matches considered and
     counted are 0, and so are created, changed, removed, and unchanged. No
     line per rating format follows.
   - **Matches have counted:** every stored rating is under "changed", because
     every number moves to the new units. Created and removed should be 0. If
     created is not 0, a match counted after the last replay and waits for this
     one. If removed is not 0, find out why before you go on, as in step 3
     above. A rating that a match already gave under `v2` is "changed" too,
     because each rating stores its replay's date.
4. Run the recompute once, also when no match has counted. It then stores a
   replay with no match, and the status shows that `v2` is ready:

   `python manage.py recompute_ratings`
5. Run the dry run again. Changed, created, and removed are 0. With no match,
   unchanged is 0 too.
6. Open the status again. `last_rating_update_at` is the time of step 4,
   `last_replay_config_version` is `1.2.0`, and `last_replay_as_of` is today's
   date in UTC. None of them names the parameter set.
7. Run the command in "Which set the ratings are from". The first line must
   start with `('v2', '90cd033631e6dc04', '1.2.0'`. The second must be `[]`, or
   `[('v2', '1.2.0')]`.

Match predictions and score simulations answer 503 from step 1 to step 4 when
ratings are stored.

What else you see when ratings were stored under `v1`:

- A rating history, the player's own and the one partners read, keeps the `v1`
  rows, with the `v2` rows after them. It looks like a jump, but only the units
  changed. Nothing in the answer marks the place: it does not name the set, and
  `delta` is null on every replay row.
  The changes that others see on a player's matches come from the same rows.
- A season or month recap that spans the change has no rating before it.
- A rating change email that was waiting says only the new rating.
- Group standing says `unavailable` until the next monthly release of the
  community charts. The two prediction charts wait for 20 new matches, so they
  can show `v1` chances for a while. The chances are in the same units.
- The community charts `rating_spread`, `ratings_by_age`, and
  `ratings_by_division` show `v1` ratings until their next release, weekly for
  the first and monthly for the other two. The answer does not name the set, so
  an app that marks a player's `v2` rating in one marks the wrong band. To take
  one down sooner, run this for each, after step 4 and never before it, because
  a chart can come back with the next daily run:

  `python manage.py withdraw_community_chart rating_spread`

  "No release has that chart." means there is nothing to take down.
  [The runbook](runbook.md#a-community-chart-is-wrong-or-unsafe) says when each
  comes back.

Do not go back to a release from before #863 once a match has counted under
`v2`. That release sends a stored rating as it is, so it can show one below 2.0:
until its own recompute in the current ratings, and for good in the history.

### The first release with match updates and reliability paths

The first release that stores match updates (#55, ADR 0162) and reliability
paths (#567, ADR 0163) needs one replay, even when production already ran its
engine version. The same replay fills both. Until one runs:

- The table of match updates is empty. Every answer that reads it, such as
  `GET /api/v1/players/{code}/stats/performance`, `versus_expected` in
  `GET /api/v1/players/{code}/stats/partners`,
  `GET /api/v1/me/insights/highlights`, and
  `GET /api/v1/me/insights/match-map`, only counts a player's matches as left
  out, apart from those a live update has rated since. The
  matches left out show the player no rating change, and the page of one says
  that OPEN has no rating change to show for it (ADR 0166). Other viewers
  of a player's match list still see the live updates' changes. No player has a
  peak
  rating (`GET /api/v1/players/{code}/peak-ratings`, and `include_peaks` in the
  partner lookup): peaks count only a replay's match updates.
- A rating's `reliability_path` is null, until a match updates that rating.

Any full replay fills them: the one an engine upgrade in the same release
needs, the weekly scheduled one, or step 4 above. When the engine did not
change, a confirmed match asks for no replay. It adds only its own match
updates and its own players' paths. Neither the status nor the dry run shows
whether they are filled (a rating counts as unchanged when only its path would
change), so run step 4 whatever steps 2 and 3 say. Run it only when every
process of the old release has stopped, because an old worker can still change
a rating and leave its path as it was.

If you go back to a release without them, its live updates and replays do not
change the match updates and paths that are already stored. After you go
forward again, run the recompute in the same way. Until then the peak ratings
miss the matches confirmed meanwhile, and can still hold the effect of one
voided meanwhile. The rating changes a player sees on their own matches do the
same: a match confirmed meanwhile shows none, and the others keep the old ones. A path can be older than its rating, and a live update can
fail when an old match update is in its way. The failed task asks for a
replay, which repairs all of these.

## The recompute

`manage.py recompute_ratings` rebuilds every rating with a full replay of
the counted ledger (ADR 0058). Each write stores its replay's `as_of` date,
config version, config fingerprint, and engine and spec versions (hard
rule 4). Run it after an engine upgrade, a change of
`OPEN_ENGINE_PARAMETER_SET`, or a bump of `OPEN_RATING_SPEC_VERSION`, once
the change is deployed. Run a dry run first:

```bash
uv run python manage.py recompute_ratings --dry-run --verbosity 2
uv run python manage.py recompute_ratings
```

It writes in one transaction, like the regular replay, so live updates wait
for it, and it is safe to run again. It also replaces every match update
(ADR 0162). It clears the replay requests that were
pending when it took the engine snapshot lock. `--dry-run` writes nothing and prints how many
ratings would be created, changed, removed, or left alone (at verbosity 2,
per rating format). It names no player. Only a dry run takes `--format`, an
`--as-of` before the latest counted match or after today (in UTC, or the
latest counted match date when later), or a `--spec-version` other than the
setting, so you can compare a replay without changing stored ratings.
