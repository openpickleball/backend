"""Releases of the community charts (#722, #723, #733, ADR 0153).

``release_weekly_charts()`` and ``release_monthly_charts()`` (the beat tasks)
read the ratings and count the matches, pass them through
``apps.insights.disclosure``, and replace the one ``CommunityRelease`` row of
their cadence. The ratings, the exact counts, and the decrypted birth years,
birth months, and gender divisions never leave them: they are not stored,
returned, or logged (CS22).

The weekly rating spread and the monthly ratings by age and by division count
the players of ``percentile_population()`` and nobody else (CS1), so a player
who leaves rankings is gone at the next release (CS5). A detail chart also
leaves out a player who hides that detail (CS2).

A period (a week from Monday, or a calendar month, in UTC) that has a
release never gets another (CS21). A run that fails leaves the last release
in place and may be repeated. ``withdraw_chart()`` takes a wrong or unsafe
chart out of the answer until its next release.

``community_insights()`` is the answer of ``GET /api/v1/insights/community``.
It reads the stored rows and never a match or a rating, and it is cached
until a release or a withdrawal commits.
"""

import hashlib
import logging
from collections import Counter
from collections.abc import Callable, Collection, Sequence
from dataclasses import asdict
from datetime import UTC, date, timedelta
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
    matches_by_format,
    matches_by_month,
    matches_by_weekday,
    rating_spread,
    ratings_by_age,
    ratings_by_division,
)
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.insights.schemas import (
    SERVED_CHARTS,
    CommunityChartOut,
    CommunityGroupOut,
    CommunityInsightsOut,
)
from apps.matches.models import Match, OfficialRatingFormat
from apps.players.age import is_adult
from apps.players.models import Visibility
from apps.ratings.cache import cached_schema, invalidate_on_commit
from apps.ratings.models import RatingReplay
from apps.ratings.percentiles import percentile_population

logger = logging.getLogger(__name__)

# How many calendar months the months chart shows, the current one included.
MONTHS_SHOWN: Final = 12

# The cache scope of everything read from a release.
COMMUNITY_SCOPE: Final = "insights:community"

# A fixed Postgres advisory lock key (signed 64 bits) that serializes
# releases and withdrawals of every cadence. Taken from a digest, like the
# percentile refresh's, so it shares no value with another lock.
_LOCK_KEY: Final = int.from_bytes(
    hashlib.sha256(b"open:insights:community-release").digest()[:8],
    "big",
    signed=True,
)

type Build = Callable[[date], Sequence[Disclosure]]


def period_start(cadence: ReleaseCadence, day: date) -> date:
    """The first day of ``day``'s week, a Monday, or of its month."""
    if cadence == ReleaseCadence.WEEKLY:
        return day - timedelta(days=day.weekday())
    return day.replace(day=1)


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
    """The one version of the ratings that were read (CS22).

    A replay writes the versions of every rating, and a rating with a later
    live update is provisional and not counted, so all rows have one version.
    Two raise, and the last release stays. With no rating to count, the newest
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
    columns = ("rating_format", "rating", "engine_version", "parameter_fingerprint")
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
    for rating_format, rating, engine, parameters in singles.union(doubles, all=True):
        ratings[rating_format].append(rating)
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
        by_age[rating_format].append(
            AgePlayer(
                birth_year=birth_year,
                rating=rating,
                shows_age=age_setting == Visibility.SIGNED_IN,
            )
        )
        by_division[rating_format].append(
            DivisionPlayer(
                division=division,
                rating=rating,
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

    Does nothing when the period has a release (CS21). The lock comes before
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
    """This week's release of the rating spread and the match charts, unless
    it has one."""
    release_charts(ReleaseCadence.WEEKLY, weekly_charts)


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
    from this one, or the next run when it is older. False when no release
    has the chart.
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
