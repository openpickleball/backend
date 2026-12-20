# Insights: codebase findings

Read on 2026-12-20 from `main` of the backend, frontend, engine, and evaluation repositories. Issue numbers with no repository name are in `openpickleball/backend`.

## The main points

1. **Insights already exists.** The app has an Insights page for each player, with a rating chart, stats, a Rating history page, a Partners page, and Compare. This plan extends it.
2. **The app is not Expo.** It is a SvelteKit web app that players can install (a PWA). There are no iOS or Android builds, so a chart library only has to work in browsers.
3. **There are no display modes yet.** The app has one standard view. A Simple view is planned (frontend#757), and on 2026-12-19 the maintainer decided that Insights and charts stay out of it. No stats-heavy or social mode exists or is planned.
4. **No setting mentions aggregate statistics.** Players can already hide their age, division, and place, and leave rankings and percentiles. The maintainer chose those as the opt-out (2026-12-20).
5. **Production had no calculated rating on 2026-12-20.** The public rating status reports no update and no replay. Every aggregate starts empty.
6. **Every rating is a demonstration rating** until #548 closes. Charts must say so and must not claim the engine is accurate.
7. **Expected results are not stored.** Performance versus expectation, upsets, partner results versus expected, and a live calibration chart all wait on openpickleball/engine#191.

## Data model

| Data | Where | Notes for Insights |
| --- | --- | --- |
| Player | `players.Player` | One per Account. Created only at age 13 or older. |
| Birth year and month | `Player.birth_year`, `birth_month` | Required at signup, self-reported, set once. **Encrypted**, so SQL cannot filter or group by age. Empty only after removal. |
| Gender division | `Player.gender_division` | Required at signup, `mens` or `womens`, set once. **Encrypted.** There is no gender field and no "prefer not to say". Empty only after removal. |
| City and region | `Player.city`, `region` | Optional plain text, usually picked from place suggestions. No country, state code, or metro area is stored. |
| Home club | `Player.home_club` | Optional. |
| Match | `matches.Match` | Singles or doubles, match type, rating format, `played_on` (required), `played_at` (optional), scoring rules, optional Event and Club. |
| Games and scores | `matches.Game` | Points for each team in each game. |
| Counted matches | `Match.objects.counted()` | The only matches that stats may use: confirmed and not held. |
| Current rating | `ratings.RatingState` | Rating, deviation, reliability, `established`, matches played, last played, provenance. |
| Rating history | `ratings.RatingHistory` | Append-only. Only a live update names its match and its change. A replay row names neither. |
| Percentile | `ratings.RatingPercentile` | Singles and doubles only, refreshed every 15 minutes. |
| Network totals | `network.NetworkSnapshot` | Rounded counts, refreshed every 15 minutes. |

Only `singles` and overall `doubles` are official ratings (ADR 0103). Mixed, men's, and women's doubles values are category stats. They reveal a gender division, so other players see them only while the player shows their division.

Matches more than 30 days old are refused (ADR 0133), so a new player cannot load an old history. Charts fill up only as people play.

## Privacy model

The backend enforces every setting. Nothing in this table is open to signed-out visitors.

| Detail | Who sees it | Adult default | Age 13 to 17 |
| --- | --- | --- | --- |
| Display name, current singles and doubles ratings, rating history, confirmed matches | Every signed-in player, with no setting (ADR 0097) | Shown | Shown, with the last name as an initial |
| Stats, partner records (`stats_visibility`) | Setting | Signed-in players | Only the player, can be widened |
| City and region | Setting | Signed-in players | Only the player, locked until 18 |
| Gender division and category stats | Setting | Signed-in players | Only the player, locked until 18 |
| Age, and the `50+` group | Setting | Signed-in players | Never shown under 18 |
| Rankings and percentile (`ranking_visibility`) | Setting | Included | Excluded, locked until 18 |
| Area rankings | Setting | Included | No effect while rankings are off |
| Public rating card (`public_card`) | Setting | **Off** | Cannot be turned on |

What this means for aggregates:

- **The sensitive facts are age, gender division, and place.** Signed-in players can already look up any active player's rating. So the risk in "median rating of women aged 50 to 59 in Missouri" is learning who is in that group.
- ADR 0132 says never to show an age in a list, because an age changes in the birth month and so reveals it. Age bands have the same problem at their edges.
- ADR 0143 already sets a rule for counts: hide anything under 10, and round the rest down to the nearest 10.
- Rankings by area and percentiles use a minimum of 5 players today.
- `GET /api/v1/status/network` is public by decision (#579, #580). It is part of the status page, not Insights.

The Privacy Policy (version 24) says OPEN does not store stats. It describes no community statistics by age, division, or place. Both need a new version before this ships.

## Engine

Version 1.0.0, parameter set `v1`. Only `apps/ratings/engine_adapter.py` imports it, and the backend never does rating math (hard rule 2).

- **Point share is the core.** Each match compares the share of points won with the share expected from the gap between the two teams' average ratings.
- **Win probability exists** (`predict_win_probability`). ADR 0146 accepts a player-facing operation for it, not built yet (#261). It covers side-out scoring only.
- **Calibration tools exist.** `prequential_predictions` predicts each match from ratings that had not seen it. `evaluate` puts point share, not win probability, into bins.
- **Reliability** is a 0 to 100 label built from rating deviation and the variety of partners and opponents. The app shows three levels (New, Building, Reliable) and never the number.

Limits on what we can truthfully show:

- **No rating range.** Reliability and rating deviation are not a calibrated error range. A shaded band around the rating line would claim something untested. openpickleball/engine#60 proposes a real one.
- **Reliability is not accuracy.** openpickleball/evaluation#18 has not passed, so app copy may not use "accurate", "trust", or "confidence" about reliability.
- **Separate groups are not comparable.** Ratings from two pools that share no players can mean different levels. Comparing average ratings between states would mislead until the pools connect.
- **The pool average barely moves.** New players start at 3.5 and the average stays near it, whatever the skill. "Rating gained by months active" does not measure improvement.
- **The evidence is small.** The published evaluation covers one club: 1,601 doubles matches and 189 players. Nothing has been checked on singles.

## Frontend

- Svelte 5, SvelteKit 3, Tailwind 4, TypeScript. Static single-page app.
- **Charts:** one hand-written SVG chart (`rating-history-chart.svelte`, 507 lines) with keyboard focus, tooltips, and match links. No chart library. The team tried one and rejected it because a single chart added 172 KB gzipped.
- **Tokens** (`app/src/routes/layout.css`): ivory and black themes, Instrument Sans for text, Krona One for the logo only. The only accent colors are green (up, confirmed), red (down, error), and amber (warning).
- **Contrast**, measured from the tokens:

| Token | On ivory | On black | Use in charts |
| --- | --- | --- | --- |
| `secondary` | 16.5 | 21.0 | Text and main marks |
| `muted` | 8.1 | 11.2 | Second series, labels |
| `faint` | 5.2 | 6.1 | Axis text, reference lines |
| `confirmed` | 7.0 | 12.6 | Gains |
| `danger` | 6.3 | 9.2 | Losses |
| `line` | 1.4 | 1.9 | Decorative grid only |

- **Rules to keep:** one Demonstration label per section, Doubles before Singles, the app never computes a rating figure, tests at 320, 375, and 1280 pixels in both themes.
- **Sharing:** no share-image code exists.

## Backend

- Django 5.2, django-ninja, Postgres, Celery with beat, and Valkey as cache and broker. There are no materialized views.
- **Patterns to reuse:**
  - `apps/network`: a scheduled task writes one already-rounded row, and the endpoint reads only that row. Exact counts are never stored.
  - `apps/ratings/percentiles.py`: a scheduled refresh under a lock that writes only changed rows.
  - `apps/ratings/cache.py`: cached answers with a clear on every change.
  - `apps/ratings/stats.py`: personal stats computed on request in two queries.
- **Scale:** rating work is expected to need a redesign near 5,000 players or 25,000 matches (#703).
- **Seed data:** `seed_dev_data` makes adults only, few matches, and no `played_at`.

## Data volume

| Environment | Players | Demographics filled in | Matches | Ratings |
| --- | --- | --- | --- | --- |
| Production | Not read | Not read | Not read | None calculated (public rating status) |
| Local development | 33 made-up | 33 of 33 for birth, division, city, and region | 64, of which 44 count toward ratings and 0 have a start time | 56, none established |
| CI | None kept | | | |

The public network stats are in `main` but not deployed yet (404 in production). I did not query the production database, because it holds personal data. To get counts only, run this in a production Django shell:

```python
from django.db.models import Count, Q
from apps.matches.models import Match
from apps.players.models import Player
from apps.ratings.models import RatingState

print(Player.objects.filter(account__is_active=True).aggregate(
    players=Count("pk"),
    birth=Count("pk", filter=Q(birth_year__isnull=False)),
    division=Count("pk", filter=Q(gender_division__isnull=False)),
    region=Count("pk", filter=~Q(region="")),
    city=Count("pk", filter=~Q(city="")),
))
print(Match.objects.counted().aggregate(
    matches=Count("pk"), with_time=Count("pk", filter=Q(played_at__isnull=False)),
))
print(RatingState.objects.values("rating_format").annotate(
    rated=Count("pk"), established=Count("pk", filter=Q(established=True)),
))
```

The division count can include a removed value stored as encrypted empty text, so treat it as an upper bound.

## Work already planned that overlaps

| Issue | What it covers |
| --- | --- |
| #55 | Performance versus expected. Decided: store per-match results from the engine. Blocked on engine#191 |
| openpickleball/engine#191 | Per-match results from a replay, and peak ratings |
| #174, frontend#365 | Peak rating |
| #261 (ADR 0146) | Win probability for a match you would play in |
| #567, frontend#576 | What would raise your reliability |
| #501 | Why a match changed your rating |
| #702, frontend#769 | Rating change on every match |
| frontend#366 | Where you stand. The percentile is already served |
| frontend#655 | Insights pages load some data twice |
| #113, frontend#369 | The existing epics for stats and for the Insights redesign |
| frontend#757 | Simple view |

Phase 4 should link these issues and extend them, not create copies.
