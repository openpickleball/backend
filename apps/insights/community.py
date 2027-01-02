"""Releases of the community charts (#722, #723, #733, #735, ADR 0153).

``release_weekly_charts()`` and ``release_monthly_charts()`` (the beat tasks)
read the ratings and count the matches, pass them through
``apps.insights.disclosure``, and replace the one ``CommunityRelease`` row of
their cadence. The ratings, the exact counts, and the decrypted birth years,
birth months, and gender divisions never leave them: they are not stored,
returned, or logged (CS22). The ratings they pass on are the shown ones
(``apps.ratings.shown``, ADR 0170): ``disclosure`` refuses one below 2.0.

The weekly rating spread and the monthly ratings by age and by division count
the players of ``percentile_population()`` and nobody else (CS1), so a player
who leaves rankings is gone at the next release (CS5). A detail chart also
leaves out a player who hides that detail (CS2).

The live predictions and the upset rate (#735, ADR 0164) read the chances
the newest replay stored. The engine groups them (hard rule 2). They have a
release of their own, ``release_prediction_charts()``, which is made again only
after ``NEW_PREDICTED_MATCHES`` more matches.

A period (a week from Monday, or a calendar month, in UTC) that has a
release never gets another (CS21). A run that fails leaves the last release
in place and may be repeated. ``withdraw_chart()`` takes a wrong or unsafe
chart out of the answer until its next release.

``community_insights()`` is the answer of ``GET /api/v1/insights/community``.
It reads the stored rows and never a match or a rating, and it is cached
until a release or a withdrawal commits. ``own_prediction_results()`` gives the
two prediction charts the same way, for ``GET /api/v1/insights/predictions``.
"""

import hashlib
import logging
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Sequence
from dataclasses import asdict
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Final

from django.db import connection, transaction
from django.db.models import Count
from django.utils import timezone

from apps.insights.disclosure import (
    METHODS_VERSION,
    MIXED_VERSIONS,
    AgePlayer,
    CommunityChart,
    Disclosure,
    DivisionPlayer,
    EngineVersion,
    PredictedMatches,
    live_predictions,
    matches_by_format,
    matches_by_month,
    matches_by_weekday,
    rating_spread,
    ratings_by_age,
    ratings_by_division,
    upset_rate,
)
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.insights.schemas import (
    SERVED_CHARTS,
    SERVED_PREDICTION_CHARTS,
    CommunityChartOut,
    CommunityGroupOut,
    CommunityInsightsOut,
    LivePredictionGroupOut,
    LivePredictionsOut,
    StoredPredictionsOut,
)
from apps.matches.models import (
    Match,
    MatchParticipant,
    MatchQuerySet,
    OfficialRatingFormat,
    Team,
)
from apps.players.age import is_adult
from apps.players.models import Visibility
from apps.ratings.cache import cached_schema, invalidate_on_commit
from apps.ratings.engine_adapter import win_prediction_groups
from apps.ratings.models import MatchUpdate, RatingReplay
from apps.ratings.percentiles import percentile_population
from apps.ratings.shown import shown_rating
from apps.ratings.stats import Outcome, games_won, outcome

logger = logging.getLogger(__name__)

# How many calendar months the months chart shows, the current one included.
MONTHS_SHOWN: Final = 12

# The cache scope of everything read from a release.
COMMUNITY_SCOPE: Final = "insights:community"

# How many matches must be new before the two prediction charts are made again
# (ADR 0164). One or two known matches would else show about what chance the
# engine gave them.
NEW_PREDICTED_MATCHES: Final = 20

# What each prediction chart counts, in the answer beside it. Change them with
# what ``prediction_charts()`` counts.
_WHICH_MATCHES: Final = (
    "This covers every singles and doubles match in OPEN that counted toward "
    "ratings when it was made.",
    "Each chance is worked out from the matches before that match, never from "
    "its own result.",
    "OPEN works out every chance again at each full recalculation, with the "
    "engine and settings it uses then. So a chance can differ from what OPEN "
    "showed on the day.",
    "It leaves out matches that had not been through a full recalculation when "
    "it was made, and matches the engine gives no chance.",
    "New players are included, and their ratings are still uncertain.",
    "OPEN makes this again only after at least "
    f"{NEW_PREDICTED_MATCHES} more matches, so it can be some weeks old. Newer "
    "matches are not in it, and a match that was voided since can still be.",
)
PREDICTION_METHODS: Final[dict[str, tuple[str, ...]]] = {
    CommunityChart.LIVE_PREDICTIONS: (
        *_WHICH_MATCHES,
        "Each match counts once, for one team that is picked without looking at "
        "the result.",
    ),
    CommunityChart.UPSET_RATE: (
        *_WHICH_MATCHES,
        "Each match counts once, for the team with the lower chance. It is an "
        "upset when that team wins.",
        "Matches with even chances are left out.",
    ),
}

# A fixed Postgres advisory lock key (signed 64 bits) that serializes
# releases and withdrawals of every cadence. Taken from a digest, like the
# percentile refresh's, so it shares no value with another lock.
_LOCK_KEY: Final = int.from_bytes(
    hashlib.sha256(b"open:insights:community-release").digest()[:8],
    "big",
    signed=True,
)

# None keeps the last release.
type Build = Callable[[date], Sequence[Disclosure] | None]


def period_start(cadence: ReleaseCadence, day: date) -> date:
    """The first day of ``day``'s month, or of its week, a Monday."""
    if cadence == ReleaseCadence.MONTHLY:
        return day.replace(day=1)
    return day - timedelta(days=day.weekday())


def _first_month(today: date) -> date:
    """The first month of the months chart. Fixed by the date alone, never by
    the matches (``matches_by_month``)."""
    months = today.year * 12 + today.month - MONTHS_SHOWN
    return date(months // 12, months % 12 + 1, 1)


def _last_replay_version() -> EngineVersion | None:
    """The versions of the newest replay, or None when none ever ran."""
    replay = (
        RatingReplay.objects.order_by("-pk")
        .values_list("engine_version", "parameter_fingerprint")
        .first()
    )
    if replay is None:
        return None
    return EngineVersion(engine_version=replay[0], parameters_version=replay[1])


def _one_version(versions: Collection[EngineVersion]) -> EngineVersion | None:
    """The one version of the ratings or chances that were read (CS22).

    A replay writes the versions of every rating, and a rating with a later
    live update is provisional and not counted, so all rows have one version.
    A replay also replaces every stored chance (ADR 0162).
    Two raise, and the last release stays. With nothing to count, the newest
    replay gives the version, so that a stored release never tells nobody from
    a few (CS17).
    """
    if len(versions) > 1:
        raise ValueError(MIXED_VERSIONS)
    return next(iter(versions), None) or _last_replay_version()


def rating_spreads() -> list[Disclosure]:
    """The spread of the singles ratings, then of the doubles ratings.

    Only ``percentile_population()`` says who counts (CS1). One query for both
    formats, which selects no player and no encrypted field. ``all`` keeps
    equal ratings, which a plain union would count once.
    """
    columns = (
        "rating_format",
        "rating",
        "params_version",
        "engine_version",
        "parameter_fingerprint",
    )
    singles, doubles = (
        percentile_population(rating_format).order_by().values_list(*columns)
        for rating_format in (
            OfficialRatingFormat.SINGLES,
            OfficialRatingFormat.DOUBLES,
        )
    )
    ratings: dict[str, list[float]] = {
        OfficialRatingFormat.SINGLES: [],
        OfficialRatingFormat.DOUBLES: [],
    }
    versions: set[EngineVersion] = set()
    for rating_format, rating, params_version, engine, parameters in singles.union(
        doubles, all=True
    ):
        ratings[rating_format].append(shown_rating(rating, params_version))
        versions.add(
            EngineVersion(engine_version=engine, parameters_version=parameters)
        )
    version = _one_version(versions)
    return [
        rating_spread(found, rating_format=rating_format, version=version)
        for rating_format, found in ratings.items()
    ]


def _last_monthly_groups() -> dict[str, list[str]]:
    """The groups that were large enough in the last monthly release, by
    ``_chart_key()`` (CS12). Empty with no release, and without the keys of a
    withdrawn chart (CS21)."""
    return (
        CommunityRelease.objects.filter(cadence=ReleaseCadence.MONTHLY)
        .values_list("large_enough", flat=True)
        .first()
        or {}
    )


def rating_details(today: date) -> list[Disclosure]:
    """The ratings by age, then by division, each for singles, then doubles.

    Run it only inside ``release_charts()``: it reads the last monthly
    release's groups (CS12), and the release lock keeps a withdrawal or
    another run from changing them meanwhile.

    ``percentile_population()`` says who can count (CS1), and every one of
    them is passed on with their own settings (CS2) and age (CS3, CS7), for
    ``disclosure`` to leave out. One query for both formats, so the four
    charts cannot disagree about a player, joined with ``all`` so that equal
    rows all count. It selects no player's id, OPEN Code, or name. The birth
    year, birth month, and gender division are decrypted here and go nowhere
    but ``disclosure`` (CS22).
    """
    singles, doubles = (
        percentile_population(rating_format)
        .order_by()
        .values_list(
            "rating_format",
            "rating",
            "params_version",
            "engine_version",
            "parameter_fingerprint",
            "player__birth_year",
            "player__birth_month",
            "player__gender_division",
            "player__privacy__age_group_visibility",
            "player__privacy__gender_division_visibility",
        )
        for rating_format in (
            OfficialRatingFormat.SINGLES,
            OfficialRatingFormat.DOUBLES,
        )
    )
    by_age: dict[str, list[AgePlayer]] = {
        OfficialRatingFormat.SINGLES: [],
        OfficialRatingFormat.DOUBLES: [],
    }
    by_division: dict[str, list[DivisionPlayer]] = {
        rating_format: [] for rating_format in by_age
    }
    versions: set[EngineVersion] = set()
    for (
        rating_format,
        rating,
        params_version,
        engine,
        parameters,
        birth_year,
        birth_month,
        division,
        age_setting,
        division_setting,
    ) in singles.union(doubles, all=True):
        versions.add(
            EngineVersion(engine_version=engine, parameters_version=parameters)
        )
        # Never so in the population (CS1), but the columns allow it.
        if birth_year is None or birth_month is None:
            continue
        shown = shown_rating(rating, params_version)
        by_age[rating_format].append(
            AgePlayer(
                birth_year=birth_year,
                rating=shown,
                shows_age=age_setting == Visibility.SIGNED_IN,
            )
        )
        by_division[rating_format].append(
            DivisionPlayer(
                division=division,
                rating=shown,
                shows_division=division_setting == Visibility.SIGNED_IN,
                # The UTC release day is never before the UTC-12 date that
                # opens the ranking setting at 18, so this leaves out nobody
                # whom that setting lets in (CS3).
                adult_on_release_day=is_adult(birth_year, birth_month, today),
            )
        )
    version = _one_version(versions)
    kept = _last_monthly_groups()
    return [
        *(
            ratings_by_age(
                players,
                rating_format=rating_format,
                release_year=today.year,
                previous=kept.get(
                    _chart_key(CommunityChart.RATINGS_BY_AGE, rating_format), ()
                ),
                version=version,
            )
            for rating_format, players in by_age.items()
        ),
        *(
            ratings_by_division(
                players,
                rating_format=rating_format,
                previous=kept.get(
                    _chart_key(CommunityChart.RATINGS_BY_DIVISION, rating_format), ()
                ),
                version=version,
            )
            for rating_format, players in by_division.items()
        ),
    ]


def match_charts(today: date) -> list[Disclosure]:
    """Counted matches (CS4) by month, weekday, and format.

    One query, so the charts cannot disagree about a match. Singles and
    doubles count together (CS6). The months are the 12 that end with
    ``today``'s, which is not over. A match can be dated tomorrow in UTC, so
    one in the next month is left out of that chart, like one from before
    the first month. The other two charts cover every counted match ever.
    """
    first, last = _first_month(today), today.replace(day=1)
    months: Counter[date] = Counter()
    weekdays: Counter[int] = Counter()
    formats: Counter[str] = Counter()
    rows = (
        Match.objects.counted()
        .order_by()
        .values_list("played_on", "format")
        .annotate(matches=Count("pk"))
    )
    for played_on, match_format, matches in rows:
        month = played_on.replace(day=1)
        if first <= month <= last:
            months[month] += matches
        weekdays[played_on.weekday()] += matches
        formats[match_format] += matches
    return [
        matches_by_month(months, first=first, last=last),
        matches_by_weekday(weekdays),
        matches_by_format(formats),
    ]


def chosen_team(match_code: str) -> Team:
    """The team whose chance and result the live predictions count (ADR 0164).

    A match counts once, so for one team, chosen without looking at the
    result. Always team A would not do: an organizer may list the winners
    first. One bit of a digest of the OPEN Code, which is random and is issued
    before anyone sees it, is the same in every release.
    """
    digest = hashlib.sha256(match_code.encode()).digest()
    return Team.B if digest[0] & 1 else Team.A


def _is_even(chance: float) -> bool:
    """Whether neither team has the lower chance. The rounding only removes
    float noise."""
    return round(chance, 9) == 0.5


def _predicted(
    predictions: list[tuple[float, bool]], version: EngineVersion | None
) -> list[PredictedMatches]:
    """The engine's groups of ``predictions``. With none, one empty group,
    since a chart takes its version from a group."""
    return [
        PredictedMatches(
            chance_from=group.chance_from,
            chance_to=group.chance_to,
            matches=group.matches,
            hits=group.wins,
            mean_chance=group.mean_predicted,
            version=version,
        )
        for group in win_prediction_groups(predictions)
    ] or [
        PredictedMatches(
            chance_from=0,
            chance_to=10,
            matches=0,
            hits=0,
            mean_chance=None,
            version=version,
        )
    ]


def _line_ups(matches: MatchQuerySet) -> dict[int, tuple[date, frozenset[int]]]:
    """The day and the players of each match that has any, by row id. The teams
    are left out."""
    days: dict[int, date] = {}
    players: defaultdict[int, set[int]] = defaultdict(set)
    rows = MatchParticipant.objects.filter(match__in=matches).values_list(
        "match_id", "match__played_on", "player_id"
    )
    for match_id, played_on, player_id in rows.iterator():
        days[match_id] = played_on
        players[match_id].add(player_id)
    return {pk: (days[pk], frozenset(found)) for pk, found in players.items()}


def _recorded_before(new: list[int], last: date) -> int:
    """How many of the ``new`` matches repeat one that was recorded by the last
    release's day: the same players on the same day (ADR 0164).

    A match voided and sent again is one that left the charts and came back,
    and enough of them would let one really new match stand alone. Nothing
    links the two rows. The score, the teams, and the status of the earlier
    one are not looked at, and neither is a match with other players: that
    would tell something about it.
    """
    line_ups = _line_ups(Match.objects.filter(pk__in=new))
    next_day = datetime.combine(last + timedelta(days=1), time.min, UTC)
    earlier = _line_ups(
        Match.objects.filter(
            created_at__lt=next_day,
            played_on__in={played_on for played_on, _ in line_ups.values()},
        )
    )
    before = set(earlier.values())
    return sum(line_up in before for line_up in line_ups.values())


def prediction_charts(today: date) -> list[Disclosure] | None:
    """How often the engine's chances came true, then how often the team with
    the lower chance won (#735, ADR 0164). None when the last release stays:
    fewer than ``NEW_PREDICTED_MATCHES`` matches of both charts are new.

    The chances of the newest replay for every counted match (CS4), singles
    and doubles together. The engine works each out from the matches before
    it. A live update's row is provisional and names no version, so it waits
    for the next replay. A doubles match counts by its overall ``doubles`` row:
    its category row names a division. Left out: a match the engine gave no
    chance, and one without a winner, which no counted match is. An even match
    is left out of the upset rate only.

    A match is new when it was recorded on a later UTC day than the last
    release, and not recorded again (``_recorded_before()``). One recorded that
    day or before is not, though it may have been confirmed or replayed since.
    An even match is not in both charts, so it is not new either. Never store,
    log, or return the count.

    One query for the matches, so the two charts and the count cannot disagree
    about one.
    """
    last = (
        CommunityRelease.objects.filter(cadence=ReleaseCadence.PREDICTIONS)
        .values_list("released_on", flat=True)
        .first()
    )
    rows = (
        MatchUpdate.objects.filter(
            match__in=Match.objects.counted(),
            replay__isnull=False,
            rating_format__in=OfficialRatingFormat.values,
            win_probability_a__isnull=False,
        )
        .order_by()
        .values(
            "pk",
            "match__public_code",
            "match_id",
            "match__created_at",
            "match__corrects",
            "win_probability_a",
            "replay__engine_version",
            "replay__parameter_fingerprint",
        )
        .annotate(**games_won())
    )
    live: list[tuple[float, bool]] = []
    upsets: list[tuple[float, bool]] = []
    new: list[int] = []
    versions: set[EngineVersion] = set()
    for row in rows.iterator():
        versions.add(
            EngineVersion(
                engine_version=row["replay__engine_version"],
                parameters_version=row["replay__parameter_fingerprint"],
            )
        )
        chance_a = row["win_probability_a"]
        result = outcome({**row, "team": Team.A})
        if chance_a is None or result == Outcome.NEITHER:
            continue
        a_won = result == Outcome.WIN
        # The other team's chance is 1 minus team A's, as in ``own_matches``.
        by_team = {
            Team.A: (chance_a, a_won),
            Team.B: (1 - chance_a, not a_won),
        }
        live.append(by_team[chosen_team(row["match__public_code"])])
        if not _is_even(chance_a):
            upsets.append(min(by_team.values()))
            if (
                last
                and row["match__corrects"] is None
                and row["match__created_at"].astimezone(UTC).date() > last
            ):
                new.append(row["match_id"])
    if last and (
        len(new) < NEW_PREDICTED_MATCHES
        or len(new) - _recorded_before(new, last) < NEW_PREDICTED_MATCHES
    ):
        return None
    version = _one_version(versions)
    return [
        live_predictions(_predicted(live, version)),
        upset_rate(_predicted(upsets, version)),
    ]


def weekly_charts(today: date) -> list[Disclosure]:
    """Every chart of the weekly release (CS21)."""
    return [*rating_spreads(), *match_charts(today)]


def monthly_charts(today: date) -> list[Disclosure]:
    """Every chart of the monthly release: the detail charts (CS21)."""
    return rating_details(today)


def _lock() -> None:
    """Hold the release lock until the transaction ends."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_LOCK_KEY])


def _large_enough(disclosures: Sequence[Disclosure]) -> dict[str, list[str]]:
    """The groups that were large enough, by chart and format (CS12)."""
    return {
        _chart_key(found.chart.chart, found.chart.rating_format): list(
            found.large_enough
        )
        for found in disclosures
        if found.large_enough
    }


def _chart_key(chart: CommunityChart, rating_format: str | None) -> str:
    return str(chart) if rating_format is None else f"{chart}:{rating_format}"


def release_charts(
    cadence: ReleaseCadence, build: Build, today: date | None = None
) -> None:
    """Replace ``cadence``'s release with ``build(today)``, once a period.

    Does nothing when the period has a release (CS21), or when ``build`` gives
    None. The lock comes before
    the row is read and the day is taken, so of two runs at once, the second
    sees the first one's release. An error rolls back and leaves the last
    release. Returns nothing and logs fixed text (CS22). ``today`` is the UTC
    date unless one is given.
    """
    with transaction.atomic():
        _lock()
        if today is None:
            today = timezone.now().astimezone(UTC).date()
        released_on = (
            CommunityRelease.objects.filter(cadence=cadence)
            .values_list("released_on", flat=True)
            .first()
        )
        if released_on is not None and (
            period_start(cadence, released_on) >= period_start(cadence, today)
        ):
            logger.info("Community charts already released for this period.")
            return
        disclosures = build(today)
        if disclosures is None:
            logger.info("Too few new matches to release these charts again.")
            return
        CommunityRelease.objects.update_or_create(
            cadence=cadence,
            defaults={
                "released_on": today,
                "methods_version": METHODS_VERSION,
                # The chart alone: the rest of a Disclosure names hidden
                # groups.
                "charts": [asdict(found.chart) for found in disclosures],
                "large_enough": _large_enough(disclosures),
            },
        )
        invalidate_on_commit(COMMUNITY_SCOPE)
    logger.info("Community charts released.")


def release_weekly_charts() -> None:
    """This week's release of the rating spread and the match charts, unless it
    has one."""
    release_charts(ReleaseCadence.WEEKLY, weekly_charts)


def release_prediction_charts() -> None:
    """A new release of the live predictions and the upset rate, unless this
    week has one or too few matches are new (ADR 0164)."""
    release_charts(ReleaseCadence.PREDICTIONS, prediction_charts)


def release_monthly_charts() -> None:
    """This month's release of the ratings by age and by division, unless it
    has one."""
    release_charts(ReleaseCadence.MONTHLY, monthly_charts)


def withdraw_chart(chart: CommunityChart) -> bool:
    """Delete ``chart``, every format of it, from every release that has it.

    For a chart found to be wrong or unsafe (CS21). Its values are deleted,
    not marked, and so are its large enough groups, which then start again
    (CS12). A release keeps its date, so the chart comes back with the first
    run of a period that has no release: the next period when the release is
    from this one, or the next run when it is older. A prediction chart also
    waits for ``NEW_PREDICTED_MATCHES`` new matches since that date (ADR 0164).
    False when no release has the chart.
    """
    withdrawn = False
    with transaction.atomic():
        _lock()
        for release in CommunityRelease.objects.all():
            kept: list[dict[str, Any]] = [
                stored for stored in release.charts if stored["chart"] != chart
            ]
            if len(kept) == len(release.charts):
                continue
            release.charts = kept
            release.large_enough = {
                key: names
                for key, names in release.large_enough.items()
                if key.split(":")[0] != chart
            }
            release.save(update_fields=["charts", "large_enough"])
            invalidate_on_commit(COMMUNITY_SCOPE)
            withdrawn = True
    if withdrawn:
        logger.info("Community chart withdrawn.")
    return withdrawn


def _stored_charts() -> CommunityInsightsOut:
    """The stored charts, in the order of ``SERVED_CHARTS``, and singles before
    doubles, as they are stored.

    Never loads ``large_enough``, and leaves out the stored versions (CS22).
    A chart this version does not serve is left out: after a rollback, a
    newer version may have stored one.
    """
    charts = [
        CommunityChartOut(
            chart=stored["chart"],
            rating_format=stored["rating_format"],
            status=stored["status"],
            released_on=release["released_on"],
            methods_version=release["methods_version"],
            demonstration=stored["demonstration"],
            progress=stored.get("progress"),
            note=stored.get("note"),
            groups=[
                CommunityGroupOut(
                    name=group["name"],
                    # Only a rating band has ends.
                    rating_from=group.get("rating_from"),
                    rating_to=group.get("rating_to"),
                    # A detail chart has a size range and statistics in
                    # place of a count.
                    count=group.get("count"),
                    size=group.get("size"),
                    median=group.get("median"),
                    middle_low=group.get("middle_low"),
                    middle_high=group.get("middle_high"),
                )
                for group in stored.get("groups", [])
            ],
        )
        for release in CommunityRelease.objects.values(
            "released_on", "methods_version", "charts"
        )
        for stored in release["charts"]
        if stored["chart"] in SERVED_CHARTS
    ]
    charts.sort(key=lambda found: SERVED_CHARTS.index(found.chart))
    return CommunityInsightsOut(charts=charts)


def community_insights() -> CommunityInsightsOut:
    """Every released community chart, the same for every Account."""
    return cached_schema(
        namespace="community-insights",
        scopes=(COMMUNITY_SCOPE,),
        variant="account",
        schema=CommunityInsightsOut,
        build=_stored_charts,
    )


def _prediction_group_out(group: dict[str, Any]) -> LivePredictionGroupOut:
    """A stored group, with its whole percents as fractions."""

    def fraction(percent: int | None) -> float | None:
        return None if percent is None else percent / 100

    # One of the fixed names of ``disclosure.CHANCE_GROUPS``.
    low, high = group["name"].split(" to ")
    return LivePredictionGroupOut(
        chance_from=int(low) / 100,
        chance_to=int(high) / 100,
        predicted_chance=fraction(group["mean_chance"]),
        win_rate=fraction(group["percentage"]),
        matches=group["matches"],
    )


def _stored_predictions() -> StoredPredictionsOut:
    """The stored prediction charts, each None when no release has it.

    Never loads ``large_enough``. A sparse chart leaves out its versions: a
    missing one would tell that no replay ever ran from a few matches (CS17).
    """
    found: dict[str, LivePredictionsOut | None] = dict.fromkeys(
        SERVED_PREDICTION_CHARTS
    )
    for release in CommunityRelease.objects.values(
        "released_on", "methods_version", "charts"
    ):
        for stored in release["charts"]:
            if stored["chart"] not in found:
                continue
            published = stored["status"] == "published"
            version = (stored["version"] if published else None) or {}
            found[stored["chart"]] = LivePredictionsOut(
                status=stored["status"],
                released_on=release["released_on"],
                methods_version=release["methods_version"],
                demonstration=stored["demonstration"],
                engine_version=version.get("engine_version"),
                parameters_version=version.get("parameters_version"),
                progress=stored.get("progress"),
                matches=stored.get("matches"),
                method=list(PREDICTION_METHODS[stored["chart"]]),
                groups=[
                    _prediction_group_out(group) for group in stored.get("groups", [])
                ],
            )
    return StoredPredictionsOut(**found)


def own_prediction_results() -> StoredPredictionsOut:
    """How predictions turned out in OPEN's own matches, the same for every
    Account."""
    return cached_schema(
        namespace="own-prediction-results",
        scopes=(COMMUNITY_SCOPE,),
        variant="account",
        schema=StoredPredictionsOut,
        build=_stored_predictions,
    )
