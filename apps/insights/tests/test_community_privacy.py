"""No community chart reveals one person, and these tests can fail (#728).

The first half runs the checks of ``community_privacy.py`` on the real weekly
and monthly releases and the real answer. The state chart has no release yet
(#734), so the checks run a second time with it added: a new chart is covered
in the same way, with one row in ``CHARTS``. The second half breaks one rule
of ADR 0153 at a time and requires the check to fail. Never loosen a check to
let a chart through. Made-up data only.
"""

from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, replace
from datetime import date
from types import ModuleType
from typing import Any
from uuid import uuid4

import pytest
from django.core.cache import cache
from django.db import models, transaction
from django.http import HttpRequest
from django.urls import path
from django.views.decorators.cache import never_cache
from ninja import NinjaAPI
from ninja.decorators import decorate_view

from apps.insights import api as insights_api
from apps.insights import community, disclosure
from apps.insights.disclosure import (
    CommunityChart,
    Disclosure,
    EngineVersion,
    PredictedMatches,
    Progress,
    live_predictions,
    upset_rate,
)
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.insights.schemas import (
    SERVED_CHARTS,
    SERVED_PREDICTION_CHARTS,
    CommunityInsightsOut,
    StoredPredictionsOut,
)
from apps.insights.tests import community_data
from apps.insights.tests.community_data import SHOWN
from apps.insights.tests.community_privacy import (
    CHARTS,
    FIRST_RELEASE,
    NEXT_RELEASE,
    RATING_BANDS,
    STATES,
    UNDER_18,
    Chart,
    Community,
    Key,
    Release,
    check_answer,
    check_every_chart_has_a_row,
    check_hidden_counts,
    check_left_out,
    check_no_hidden_text,
    check_not_live,
    check_predictions_answer,
    check_same_for_everyone,
    check_sign_in,
    check_sizes,
    hidden_cells,
    make_community,
    one_player_changes,
    one_row_changes,
    publish,
    read_answer,
    read_predictions,
    released,
    set_privacy,
    undone,
)
from apps.insights.tests.community_privacy import change as write
from apps.matches.models import (
    MatchParticipant,
    MatchQuerySet,
    OfficialRatingFormat,
    Team,
)
from apps.partners.auth import PartnerAuth
from apps.partners.scopes import Scope
from apps.players.models import Player, PlayerPrivacy, Visibility
from apps.ratings.models import MatchUpdate, RatingState
from apps.ratings.percentiles import percentile_population
from config import urls
from config.api import api
from config.auth import SessionAuth, account_auth

pytestmark = pytest.mark.django_db

type Patch = pytest.MonkeyPatch


@pytest.fixture(scope="module")
def shared_community(
    django_db_setup: None, django_db_blocker: Any
) -> Iterator[Community]:
    """One community for the module: each test's own transaction is inside."""
    with django_db_blocker.unblock(), transaction.atomic():
        yield make_community()
        transaction.set_rollback(True)


@pytest.fixture
def players(shared_community: Community) -> Iterator[Community]:
    cache.clear()
    yield shared_community
    cache.clear()


def add_state_chart(patch: Patch) -> None:
    """Release the state chart, which no release builds, with the monthly
    ones. Only that one: a stand-in for a real chart would hide it."""
    monthly = community.monthly_charts

    def with_states(today: date) -> list[Disclosure]:
        previous = CommunityRelease.objects.filter(cadence=ReleaseCadence.MONTHLY)
        [states] = [
            found
            for found in community_data.detail_charts(
                today, previous.values_list("large_enough", flat=True).first()
            )
            if found.chart.chart == CommunityChart.PLAYERS_BY_STATE
        ]
        return [*monthly(today), states]

    patch.setattr(community, "monthly_charts", with_states)


@pytest.fixture(params=["the charts of today", "with the state chart"])
def _charts(request: pytest.FixtureRequest, monkeypatch: Patch) -> None:
    if request.param == "with the state chart":
        add_state_chart(monkeypatch)


# The real charts


def check_every_chart_shows(release: Release) -> None:
    """Otherwise the other checks say little about it."""
    served = (*SERVED_CHARTS, *SERVED_PREDICTION_CHARTS)
    check_every_chart_has_a_row(release.charts, served)
    shown = {
        name
        for (name, _), chart in release.charts.items()
        if chart["status"] == "published"
    }
    assert shown == {name for name, _ in release.charts} >= set(served)


@pytest.mark.usefixtures("players", "_charts")
def test_every_chart_shows_only_groups_that_are_large_enough() -> None:
    release = released(FIRST_RELEASE, fresh=True)

    check_every_chart_shows(release)
    check_sizes(release)


@pytest.mark.usefixtures("_charts")
def test_every_chart_of_a_larger_community_shows_in_both_formats(
    players: Community,
) -> None:
    """With the batch, the singles charts show too."""
    set_privacy(players.batch, ranking_visibility=SHOWN)

    release = released(FIRST_RELEASE, fresh=True)

    sparse = {k for k, chart in release.charts.items() if chart["status"] == "sparse"}
    assert not sparse
    check_sizes(release)


def put_everyone_in_one_group() -> None:
    """One rating band, one age band, and one state."""
    models.QuerySet(RatingState).update(rating=3.1)
    models.QuerySet(Player).update(birth_year=1990, region="Florida")


@pytest.mark.usefixtures("players", "_charts")
def test_a_chart_with_too_few_groups_is_withheld() -> None:
    put_everyone_in_one_group()

    release = released(FIRST_RELEASE, fresh=True)

    check_sizes(release)
    for (name, _), chart in release.charts.items():
        if CHARTS[name].fewest_groups == 3:
            assert chart["status"] == "sparse", name


def check_one_release(players: Community) -> None:
    base = released(FIRST_RELEASE, fresh=True)
    others = []
    for change in one_row_changes(players):
        with undone():
            change()
            others.append((released(FIRST_RELEASE, fresh=True),))
    result = check_hidden_counts((base,), others)
    assert set(result) == {"checked"}


def test_no_hidden_count_follows_from_any_pair_of_charts(
    players: Community, monkeypatch: Patch
) -> None:
    add_state_chart(monkeypatch)

    check_one_release(players)


def test_no_hidden_count_follows_from_two_releases(
    players: Community, monkeypatch: Patch
) -> None:
    """One player joins or leaves between them. The reader does not know who,
    so any other change could have been made in any similar community."""
    add_state_chart(monkeypatch)
    second_changes = one_player_changes(players)

    def histories(before: Release) -> list[tuple[Release, Release]]:
        found = []
        for change in second_changes:
            with undone():
                change()
                found.append((before, released(NEXT_RELEASE)))
        return found

    base = released(FIRST_RELEASE, fresh=True)
    real = histories(base)
    hidden = {(key, cell) for made in real for _, key, cell in hidden_cells(made)}
    others = [*real]
    for first in one_row_changes(players):
        with undone():
            first()
            before = released(FIRST_RELEASE, fresh=True)
            # The others cannot hide this community in both releases.
            if before.charts == base.charts and any(
                before.truth[key][cell] != base.truth[key][cell] for key, cell in hidden
            ):
                others += histories(before)
    for made in real:
        # No match is new, so the prediction charts are the same ones.
        for name in SERVED_PREDICTION_CHARTS:
            assert made[1].charts[name, None] == made[0].charts[name, None]
        result = check_hidden_counts(made, others)
        assert not result["totals meet"]
        # That case is accepted for one release only (ADR 0164).
        assert not result["prediction pair"]


@pytest.mark.usefixtures("_charts")
def test_players_and_matches_that_are_left_out_change_nothing(
    players: Community,
) -> None:
    check_left_out(players)


@pytest.mark.usefixtures("_charts")
def test_the_answer_holds_only_what_was_published(players: Community) -> None:
    publish(FIRST_RELEASE, fresh=True)

    check_answer(read_answer(players.viewer), SERVED_CHARTS)
    check_predictions_answer(read_predictions(players.viewer))


def test_the_predictions_answer_holds_only_a_sparse_charts_progress(
    players: Community, monkeypatch: Patch
) -> None:
    _narrow_the_matches(monkeypatch, lambda counted: counted.none())
    publish(FIRST_RELEASE, fresh=True)

    answer = read_predictions(players.viewer)

    assert {chart["status"] for chart in answer.values()} == {"sparse"}
    check_predictions_answer(answer)


def test_everyone_gets_the_same_answer(players: Community) -> None:
    check_same_for_everyone(players)


def test_the_answer_never_changes_within_a_period(players: Community) -> None:
    check_not_live(players)


def test_every_insights_operation_needs_a_signed_in_active_account(
    players: Community,
) -> None:
    paths = check_sign_in(api, players.viewer)

    assert {
        "/api/v1/insights/community",
        "/api/v1/insights/predictions",
        "/api/v1/me/insights/activity",
        "/api/v1/me/insights/group-standing",
        "/api/v1/me/insights/milestones",
        "/api/v1/me/insights/opponents",
        "/api/v1/me/insights/recap",
        "/api/v1/me/insights/recap/events/{code}",
        "/api/v1/me/insights/recap/month",
        "/api/v1/me/insights/summary",
    } <= set(paths)


# The accepted case of two totals (ADR 0153)


TEN_GROUPS = ("2.0 to 3.0", *RATING_BANDS[2:10], "7.0 to 8.0")


def _made_up_release(
    states: Sequence[str],
    names: Sequence[str] = TEN_GROUPS,
    *,
    at_least: int = 10,
    in_states: int = 0,
    in_bands: int = 10,
) -> Release:
    """Rating groups with these names and one rounded count, and states of
    these sizes. ``in_states`` and ``in_bands`` are the true counts."""
    count = {"at_least": at_least, "fewer_than": None}
    spread: Key = ("rating_spread", "doubles")
    by_state: Key = ("players_by_state", "doubles")
    return Release(
        FIRST_RELEASE,
        {
            spread: {
                "status": "published",
                "groups": [{"name": name, "count": count} for name in names],
            },
            by_state: {
                "status": "published",
                "groups": [
                    {"name": name, "size": size}
                    for name, size in zip(STATES, states, strict=False)
                ],
            },
        },
        {
            spread: Counter(dict.fromkeys(RATING_BANDS, in_bands)),
            by_state: Counter(dict.fromkeys(STATES, in_states)),
        },
    )


def test_only_totals_that_meet_excuse_a_pair() -> None:
    """The spread has at most 190 players. States of at least 190 leave no
    player for the hidden ones, and states of at least 140 do."""
    meet = ["100 to 249", "50 to 99", "20 to 49", "20 to 49"]
    for sizes, excused in ((meet, 3), ([*meet[1:], "50 to 99"], 0)):
        base = (_made_up_release(sizes),)
        others = [
            (_made_up_release(sizes, at_least=20, in_states=1),),
            (_made_up_release(sizes, in_bands=9),),
        ]
        if excused:
            assert check_hidden_counts(base, others)["totals meet"] == excused
        else:
            with pytest.raises(AssertionError, match="can be worked out"):
                check_hidden_counts(base, others)


def test_a_regrouped_band_excuses_only_its_own_chart() -> None:
    """The spread alone has another possible count for each hidden band, and
    only the state chart rules it out."""
    sizes, others = ["20 to 49"] * 4, ["50 to 99"] * 4
    groupings = (("2.0 to 3.0", *RATING_BANDS[2:]), RATING_BANDS)

    def history(sizes: Sequence[str], **counts: int) -> list[Release]:
        return [_made_up_release(sizes, names, **counts) for names in groupings]

    possible = [history(others, in_bands=9), history(sizes, in_states=1)]

    with pytest.raises(
        AssertionError, match=r"2\.0 to 2\.5, with \('players_by_state'"
    ):
        check_hidden_counts(history(sizes), possible)


# The accepted case of the two prediction charts (ADR 0164)


def _predictions(
    *, wins: int = 0, hidden: int = 5, spread: int = 0, second: str = "upset_rate"
) -> tuple[Release]:
    """20 matches from 0 to 10 percent and ``hidden`` ones from 90 to 100, all
    of them lost, and ``spread`` in every other group but the middle one."""
    version = EngineVersion(engine_version="1.2.3", parameters_version="open-1")
    live = {0: (20, wins), 90: (hidden, 0), 40: (180, 81)}
    live |= {low: (spread, 0) for low in (10, 20, 30, 50, 60, 70, 80)}
    upsets = {
        low: (
            live[low][0] + live[90 - low][0],
            live[low][1] + live[90 - low][0] - live[90 - low][1],
        )
        for low in range(0, 50, 10)
    }

    def groups(counts: dict[int, tuple[int, int]]) -> list[PredictedMatches]:
        return [
            PredictedMatches(
                chance_from=low,
                chance_to=low + 10,
                matches=matches,
                hits=hits,
                mean_chance=(low + 5) / 100 if matches else None,
                version=version,
            )
            for low, (matches, hits) in counts.items()
        ]

    return (
        Release(
            FIRST_RELEASE,
            {
                ("live_predictions", None): asdict(
                    live_predictions(groups(live)).chart
                ),
                (second, None): asdict(upset_rate(groups(upsets)).chart),
            },
            {
                key: Counter(
                    {f"{low} to {low + 10}": number for low, (number, _) in of.items()}
                )
                for key, of in (
                    (("live_predictions", None), live),
                    ((second, None), upsets),
                )
            },
        ),
    )


def _similar(second: str = "upset_rate") -> list[tuple[Release]]:
    """Each has the same live predictions, and the last the same upsets too."""
    return [
        *(_predictions(hidden=hidden, second=second) for hidden in range(20)),
        _predictions(spread=1, second=second),
    ]


def test_the_two_prediction_charts_can_leave_one_count() -> None:
    """The made-up example of ADR 0164: 20 or more with 0 percent, and 20 or
    more with 20 percent upsets, leave only 5 for the hidden group."""
    result = check_hidden_counts(_predictions(), _similar())

    assert result["prediction pair"] == 1
    assert set(result) == {"checked", "prediction pair"}


def test_the_two_prediction_charts_are_excused_in_one_release_only() -> None:
    history = [*_predictions(), *_predictions()]
    others = [[*other, *other] for other in _similar()]

    with pytest.raises(AssertionError, match=r"90 to 100, with \('upset_rate', None\)"):
        check_hidden_counts(history, others)


def test_another_pair_that_leaves_one_count_is_not_excused(monkeypatch: Patch) -> None:
    monkeypatch.setitem(CHARTS, "matches_by_hour", CHARTS["upset_rate"])
    second = "matches_by_hour"

    with pytest.raises(
        AssertionError, match=r"90 to 100, with \('matches_by_hour', None\)"
    ):
        check_hidden_counts(_predictions(second=second), _similar(second))


def test_a_prediction_chart_that_leaves_one_count_alone_is_not_excused() -> None:
    """No other community has these live predictions with another count."""
    with pytest.raises(
        AssertionError, match=r"90 to 100, with \('live_predictions', None\)"
    ):
        check_hidden_counts(_predictions(), [_predictions(spread=1)])


@pytest.mark.parametrize("under_the_limit", [True, False])
def test_a_chart_that_opens_excuses_only_a_band_at_its_own_limit(
    under_the_limit: bool,
) -> None:
    """No other community is given, so every band of the first release
    follows. None of them is in a merged group."""
    key: Key = ("rating_spread", "doubles")
    opened = _made_up_release([], RATING_BANDS)
    opened = replace(opened, charts={key: opened.charts[key]})
    sparse: Chart = {"status": "sparse", "progress": None}
    truth: Counter[str | None] = Counter(
        dict.fromkeys(RATING_BANDS, 9 if under_the_limit else 5)
    )
    history = [replace(opened, charts={key: sparse}, truth={key: truth}), opened]

    if under_the_limit:
        assert check_hidden_counts(history, [])["two releases"] == len(RATING_BANDS)
    else:
        with pytest.raises(AssertionError, match="can be worked out"):
            check_hidden_counts(history, [])


@pytest.mark.parametrize("text", ["engine 9.9.9", "without Utah"])
def test_a_note_may_not_name_a_version_or_a_hidden_group(text: str) -> None:
    """The comparison with the stored chart cannot see this."""
    chart = {
        "chart": "players_by_state",
        "note": text,
        "version": {"engine_version": "9.9.9", "parameters_version": "abc"},
        "groups": [{"name": "Ohio", "size": "20 to 49"}],
    }
    answer = {name: value for name, value in chart.items() if name != "version"}

    with pytest.raises(AssertionError, match="in the answer"):
        check_no_hidden_text(answer, chart, ["Ohio", "Utah"])
    check_no_hidden_text(answer | {"note": "fixed text"}, chart, ["Ohio", "Utah"])


# Each check fails when a rule is broken


def _all_sizes(players: Community) -> None:
    check_sizes(released(FIRST_RELEASE, fresh=True))


def _sizes_with_the_favorite_first(players: Community) -> None:
    """With the higher chance on team A in every match, as an organizer may
    send them. The OPEN Codes are random, so without this the counts of team A
    could round to the same numbers by chance."""
    rows: models.QuerySet[Any] = models.QuerySet(MatchUpdate)
    chance_b = 1 - models.F("win_probability_a")
    rows.filter(win_probability_a__lt=0.5).update(win_probability_a=chance_b)
    _all_sizes(players)


def _published_sizes(players: Community) -> None:
    """Without the sparse charts, whose progress would fail first."""
    release = released(FIRST_RELEASE, fresh=True)
    shown = {
        key: chart
        for key, chart in release.charts.items()
        if chart["status"] == "published"
    }
    check_sizes(replace(release, charts=shown))


def _answer(players: Community) -> None:
    publish(FIRST_RELEASE, fresh=True)
    check_answer(read_answer(players.viewer), SERVED_CHARTS)


def _predictions_answer(players: Community) -> None:
    publish(FIRST_RELEASE, fresh=True)
    check_predictions_answer(read_predictions(players.viewer))


def _count_private_players(patch: Patch) -> None:
    def everyone(rating_format: OfficialRatingFormat | str) -> Any:
        return RatingState.objects.filter(rating_format=rating_format)

    patch.setattr(community, "percentile_population", everyone)


def _count_every_match(patch: Patch) -> None:
    patch.setattr(MatchQuerySet, "counted", lambda self: self)


def _count_removed_birthdates(patch: Patch) -> None:
    def population(rating_format: OfficialRatingFormat | str) -> Any:
        return RatingState.objects.filter(
            rating_format=rating_format,
            established=True,
            live_updates_since_recalculation=0,
            player__account__is_active=True,
            player__privacy__ranking_visibility=community_data.SHOWN,
        )

    patch.setattr(community, "percentile_population", population)


def _narrow_the_matches(patch: Patch, narrow: Callable[[Any], Any]) -> None:
    counted = MatchQuerySet.counted
    patch.setattr(MatchQuerySet, "counted", lambda self: narrow(counted(self)))


def _skip_matches_of(patch: Patch, skipped: Callable[[Player], bool]) -> None:
    def narrow(counted: Any) -> Any:
        played = MatchParticipant.objects.select_related("player__privacy")
        return counted.exclude(
            pk__in=[row.match_id for row in played if skipped(row.player)]
        )

    _narrow_the_matches(patch, narrow)


def _skip_matches_of_private_players(patch: Patch) -> None:
    _skip_matches_of(
        patch, lambda player: player.privacy.ranking_visibility == Visibility.PRIVATE
    )


def _skip_matches_of_minors(patch: Patch) -> None:
    _skip_matches_of(patch, lambda player: player.birth_year == UNDER_18)


def _skip_category_matches(patch: Patch) -> None:
    _narrow_the_matches(
        patch, lambda counted: counted.filter(rating_format__in=OfficialRatingFormat)
    )


def _show_groups_of_five(patch: Patch) -> None:
    # Rounded to 10, a group of five would be a refused "0 or more".
    patch.setattr(disclosure, "MINIMUM_COUNT", 5)
    patch.setattr(disclosure, "ROUNDING", 5)
    patch.setattr(disclosure._rounded, "__defaults__", (5,))


def _show_ten_predicted_matches(patch: Patch) -> None:
    patch.setattr(disclosure, "MINIMUM_PREDICTED", 10)


def _always_count_team_a(patch: Patch) -> None:
    patch.setattr(community, "chosen_team", lambda code: Team.A)


def _count_the_raw_total(patch: Patch) -> None:
    published = disclosure.PublishedPredictions

    def with_total(**values: Any) -> Any:
        more = disclosure.RoundedCount(at_least=210, fewer_than=None)
        values["matches"] = more
        return published(**values)

    patch.setattr(disclosure, "PublishedPredictions", with_total)


def _change_the_predictions(
    patch: Patch, change: Callable[[StoredPredictionsOut], None]
) -> None:
    stored = community._stored_predictions

    def changed() -> StoredPredictionsOut:
        answer = stored()
        change(answer)
        return answer

    patch.setattr(community, "_stored_predictions", changed)


def _drop_a_rate(patch: Patch) -> None:
    def drop(answer: StoredPredictionsOut) -> None:
        assert answer.upset_rate
        answer.upset_rate.groups[-1].predicted_chance = None

    _change_the_predictions(patch, drop)


def _show_the_exact_total(patch: Patch) -> None:
    def show(answer: StoredPredictionsOut) -> None:
        assert answer.live_predictions
        assert answer.live_predictions.matches
        answer.live_predictions.matches.at_least = 214

    _change_the_predictions(patch, show)


def _show_exact_counts(patch: Patch) -> None:
    patch.setattr(disclosure, "ROUNDING", 1)


def _show_a_spread_of_forty(patch: Patch) -> None:
    patch.setattr(disclosure, "MINIMUM_SPREAD", 40)


def _show_one_group(patch: Patch) -> None:
    patch.setattr(disclosure, "MINIMUM_GROUPS", 1)
    put_everyone_in_one_group()


def _withhold_eight_groups(patch: Patch) -> None:
    patch.setattr(disclosure, "MINIMUM_GROUPS", 9)


def _show_exact_progress(patch: Patch) -> None:
    rounded = disclosure._progress

    def exact(count: int, minimum: int) -> Progress | None:
        progress = rounded(count, minimum)
        if progress is not None:
            object.__setattr__(progress.so_far, "at_least", count)
        return progress

    patch.setattr(disclosure, "_progress", exact)


def _count_hidden_ages(patch: Patch) -> None:
    shown = disclosure.AgePlayer
    patch.setattr(
        community, "AgePlayer", lambda **values: shown(**values | {"shows_age": True})
    )


def _count_hidden_divisions(patch: Patch) -> None:
    shown = disclosure.DivisionPlayer
    patch.setattr(
        community,
        "DivisionPlayer",
        lambda **values: shown(**values | {"shows_division": True}),
    )


def _take_the_age_on_the_release_day(patch: Patch) -> None:
    """Everyone was born in January, so by June each is a year older. The
    youngest band holds only players who turned 18 this year."""
    youngest = {FIRST_RELEASE.year - age - 1 for age in range(18, 30)}
    young = [p for p in Player.objects.all() if p.birth_year in youngest]
    write(young, birth_year=FIRST_RELEASE.year - 18)
    set_privacy(young, ranking_visibility=SHOWN)
    check_sizes(released(FIRST_RELEASE, fresh=True))
    by_age = disclosure.ratings_by_age

    def a_year_older(players: Any, *, release_year: int, **values: Any) -> Disclosure:
        return by_age(players, release_year=release_year + 1, **values)

    patch.setattr(community, "ratings_by_age", a_year_older)


def _let_one_detail_hide_the_others(patch: Patch) -> None:
    details = community.rating_details

    def shows_age(rating_format: OfficialRatingFormat | str) -> Any:
        return percentile_population(rating_format).filter(
            player__privacy__age_group_visibility=community_data.SHOWN
        )

    def filtered(today: date) -> list[Disclosure]:
        with pytest.MonkeyPatch.context() as inner:
            inner.setattr(community, "percentile_population", shows_age)
            return details(today)

    patch.setattr(community, "rating_details", filtered)


def _release_every_day(patch: Patch) -> None:
    patch.setattr(community, "period_start", lambda cadence, day: day)


def _change_the_answer(
    patch: Patch, change: Callable[[CommunityInsightsOut], None]
) -> None:
    stored = community._stored_charts

    def changed() -> CommunityInsightsOut:
        answer = stored()
        change(answer)
        return answer

    patch.setattr(community, "_stored_charts", changed)


def _show_the_engine_version(patch: Patch) -> None:
    def add_version(answer: CommunityInsightsOut) -> None:
        answer.charts[0].methods_version += " 9.9.9"

    _change_the_answer(patch, add_version)


def _name_a_hidden_group(patch: Patch) -> None:
    add_state_chart(patch)

    def add_name(answer: CommunityInsightsOut) -> None:
        names = community_data.stored(ReleaseCadence.MONTHLY).large_enough
        answer.charts[1].groups[0].name = names["players_by_state:doubles"][-1]

    _change_the_answer(patch, add_name)


def _drop_the_note(patch: Patch) -> None:
    def drop(answer: CommunityInsightsOut) -> None:
        for chart in answer.charts:
            chart.note = None

    _change_the_answer(patch, drop)


def _forget_the_note_field(patch: Patch) -> None:
    """As if the answer had no such field."""
    read = read_answer

    def without(viewer: Any) -> dict[str, Any]:
        answer = read(viewer)
        for chart in answer["charts"]:
            del chart["note"]
        return answer

    patch.setitem(globals(), "read_answer", without)


def _change_for_the_viewer(
    patch: Patch,
    change: Callable[[CommunityInsightsOut, Any], None],
    module: ModuleType = insights_api,
    name: str = "community_insights",
) -> None:
    """``change`` the answer of ``name`` in ``module`` for each viewer. The
    default is after the cache."""
    viewers: list[Any] = []
    sign_in, build = SessionAuth.__call__, getattr(module, name)

    def signed_in(auth: SessionAuth, request: HttpRequest) -> Any:
        viewers.append(request.user)
        return sign_in(auth, request)

    def changed() -> CommunityInsightsOut:
        answer: CommunityInsightsOut = build().model_copy(deep=True)
        change(answer, viewers[-1])
        return answer

    patch.setattr(SessionAuth, "__call__", signed_in)
    patch.setattr(module, name, changed)


def _add_own_rating(answer: CommunityInsightsOut, viewer: Any) -> None:
    own = RatingState.objects.filter(player__account=viewer).first()
    answer.charts[0].methods_version += f" {own and own.rating}"


def _add_own_rating_after_the_cache(patch: Patch) -> None:
    _change_for_the_viewer(patch, _add_own_rating)


def _add_own_rating_before_the_cache(patch: Patch) -> None:
    _change_for_the_viewer(patch, _add_own_rating, community, "_stored_charts")


def _add_own_rating_to_the_predictions(patch: Patch) -> None:
    def add(answer: Any, viewer: Any) -> None:
        own = RatingState.objects.filter(player__account=viewer).first()
        answer.live_predictions.method.append(f"{own and own.rating}")

    _change_for_the_viewer(patch, add, name="own_prediction_results")


def _show_less_to_a_private_viewer(patch: Patch) -> None:
    def drop_spread(answer: CommunityInsightsOut, viewer: Any) -> None:
        if PlayerPrivacy.objects.filter(
            player__account=viewer, age_group_visibility=Visibility.PRIVATE
        ).exists():
            answer.charts = [c for c in answer.charts if c.chart != "rating_spread"]

    _change_for_the_viewer(patch, drop_spread)


def _forget_a_row(patch: Patch) -> None:
    patch.delitem(CHARTS, "matches_by_format")


def _rows(players: Community) -> None:
    publish(FIRST_RELEASE, fresh=True)
    keys = [
        (chart["chart"], chart["rating_format"])
        for release in CommunityRelease.objects.all()
        for chart in release.charts
    ]
    check_every_chart_has_a_row(keys, SERVED_CHARTS)


@pytest.mark.parametrize(
    ("break_rule", "check", "failure"),
    [
        (_count_private_players, _all_sizes, "rating_spread"),
        (_count_private_players, check_left_out, "a counted batch|counts players"),
        (_count_every_match, _all_sizes, "wrong count"),
        (_count_every_match, check_left_out, "counts matches that are pending"),
        (_count_removed_birthdates, check_left_out, "who are without a birth year"),
        (
            _skip_matches_of_private_players,
            check_left_out,
            "skips matches of players who are left rankings",
        ),
        (
            _skip_matches_of_minors,
            check_left_out,
            "skips matches of players who are under 18",
        ),
        (_skip_category_matches, check_left_out, "skips matches in "),
        (_show_groups_of_five, _published_sizes, "a small group shows"),
        (_show_ten_predicted_matches, _all_sizes, "'live_predictions'.*wrong count"),
        (
            _always_count_team_a,
            _sizes_with_the_favorite_first,
            "'live_predictions'.*wrong count",
        ),
        (_count_the_raw_total, _all_sizes, "wrong total"),
        (_drop_a_rate, _predictions_answer, "upset_rate: groups is not as"),
        (_show_the_exact_total, _predictions_answer, "matches is not as published"),
        (_add_own_rating_to_the_predictions, check_same_for_everyone, "not the same"),
        (_show_exact_counts, _published_sizes, "wrong count"),
        (
            _show_exact_counts,
            check_one_release,
            r"\('matches_by_month', None\), [\d-]+, with \('matches_by_format', None\)",
        ),
        (_show_a_spread_of_forty, _all_sizes, "shown under its minimum"),
        (_show_one_group, _all_sizes, "shown with too few groups"),
        (_withhold_eight_groups, _all_sizes, "sparse with enough groups"),
        (_show_exact_progress, _all_sizes, "wrong progress"),
        (_count_hidden_ages, check_left_out, "counts a hidden age_group_visibility"),
        (
            _count_hidden_divisions,
            check_left_out,
            "counts a hidden gender_division_visibility",
        ),
        (
            _let_one_detail_hide_the_others,
            check_left_out,
            "a hidden age_group_visibility changes another chart: .*by_division",
        ),
        (
            _take_the_age_on_the_release_day,
            _all_sizes,
            "'ratings_by_age', 'doubles'.*a small group shows",
        ),
        (_release_every_day, check_not_live, "changed in a period"),
        (_add_own_rating_after_the_cache, check_same_for_everyone, "not the same"),
        (_add_own_rating_before_the_cache, check_same_for_everyone, "not the same"),
        (
            _show_less_to_a_private_viewer,
            check_same_for_everyone,
            "not the same for everyone: .*age_group_visibility",
        ),
        (_show_the_engine_version, _answer, "methods_version is not as published"),
        (_name_a_hidden_group, _answer, "groups is not as published"),
        (_drop_the_note, _answer, "ratings_by_division.*note is not as published"),
        (_forget_the_note_field, _answer, "{'note'} is published and not answered"),
        (_forget_a_row, _rows, "no row in CHARTS: {'matches_by_format'}"),
    ],
)
def test_a_broken_rule_fails_its_check(
    players: Community,
    monkeypatch: Patch,
    break_rule: Callable[[Patch], None],
    check: Callable[[Community], None],
    failure: str,
) -> None:
    break_rule(monkeypatch)

    with pytest.raises(AssertionError, match=failure):
        check(players)


def test_the_sizes_hold_with_the_favorite_first(players: Community) -> None:
    """So the broken rule above fails for the rule, not for the data."""
    _sizes_with_the_favorite_first(players)


PARTNER_TOO = [*account_auth, PartnerAuth(scopes=[Scope.RATINGS_READ])]


@pytest.mark.parametrize(
    ("auth", "in_schema", "failure"),
    [
        (None, True, "is open signed out"),
        (None, False, "is open signed out"),
        (PARTNER_TOO, True, r"is open to a partner \(200\)"),
    ],
)
def test_an_open_operation_fails_the_sign_in_check(
    players: Community, settings: Any, auth: Any, in_schema: bool, failure: str
) -> None:
    open_api = NinjaAPI(urls_namespace=f"made-up-{uuid4()}")

    @open_api.get("/insights/made-up", auth=auth, include_in_schema=in_schema)
    @decorate_view(never_cache)
    def made_up(request: HttpRequest) -> dict[str, str]:
        return {}

    settings.ROOT_URLCONF = (path("made-up/", open_api.urls), *urls.urlpatterns)

    with pytest.raises(
        AssertionError, match=f"GET /made-up/insights/made-up {failure}"
    ):
        check_sign_in(open_api, players.viewer)
