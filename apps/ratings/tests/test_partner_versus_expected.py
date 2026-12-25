"""Your results with each partner against what was expected (issue #732).

``GET /api/v1/players/{code}/stats/partners`` gives the player's own
Account, and nobody else, ``versus_expected`` for each named partner: how
their team did in the doubles matches they played together, against what the
engine expected (ADR 0162). Every other answer keeps the exact bytes it had
before, with no key for it. Made-up data only.
"""

from collections.abc import Callable, Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from pytest_django import DjangoAssertNumQueries

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.matches.models import Match, RatingFormat, Team
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import MatchUpdate, RatingReplay
from apps.ratings.own_matches import StoredMatches, own_stored_matches
from apps.ratings.records import partner_records
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_replay

pytestmark = pytest.mark.django_db

DAY = date(2026, 3, 1)
ONE_DAY = timedelta(days=1)
WON = ((11, 5), (11, 7))
LOST = ((5, 11), (7, 11))


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The per-Account throttle's counters live in the cache.
    cache.clear()
    yield
    cache.clear()


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def ask(client: Client, player: Player, **params: str) -> Any:
    response = client.get(
        f"/api/v1/players/{player.public_code}/stats/partners", params
    )
    assert response.status_code == 200, response.content
    return response


def named(display_name: str) -> Player:
    player: Player = PlayerFactory.create()
    Player.objects.filter(pk=player.pk).update(display_name=display_name)
    player.refresh_from_db()
    return player


def deactivate(player: Player) -> None:
    account = player.account
    account.is_active = False
    account.save(update_fields=["is_active"])


def delete(player: Player) -> None:
    delete_account(player.account, actor=player.account)


def together(
    me: Player,
    partner: Player,
    *,
    on: date = DAY,
    team: Team = Team.A,
    games: Any = WON,
    opponents: list[Player] | None = None,
    **extra: Any,
) -> Match:
    """A counted doubles match with ``me`` and ``partner`` on ``team``."""
    others = opponents or [PlayerFactory.create(), PlayerFactory.create()]
    other_team = Team.B if team == Team.A else Team.A
    match, _ = saved_match(
        players={team: [me, partner], other_team: others},
        games=games,
        played_on=on,
        **extra,
    )
    return match


def reported(
    match: Match,
    expected_a: float,
    actual_a: float,
    replay: RatingReplay | None,
    rating_format: str = RatingFormat.DOUBLES,
) -> None:
    """Store what the engine reported for ``match``, with chosen shares."""
    MatchUpdate(
        match=match,
        replay=replay,
        rating_format=rating_format,
        expected_a=expected_a,
        actual_a=actual_a,
        win_probability_a=0.5,
        players={},
    ).save()


@pytest.fixture
def me() -> Player:
    return named("Robin Example")


@pytest.fixture
def partner() -> Player:
    return named("Casey Sample")


@pytest.fixture
def replay() -> RatingReplay:
    return make_replay()


# What everyone else gets: unchanged


@pytest.mark.parametrize("who", ["stranger", "partner", "preview"])
def test_everyone_else_gets_the_same_bytes_and_headers_as_before(
    me: Player, partner: Player, replay: RatingReplay, who: str
) -> None:
    gone = named("Hidden Person")
    for number in range(6):
        reported(together(me, partner, on=DAY + number * ONE_DAY), 0.5, 0.75, replay)
    reported(together(me, gone, games=LOST), 0.5, 0.25, replay)
    deactivate(gone)
    accounts = {"stranger": UserFactory.create, "partner": lambda: partner.account}
    account = accounts.get(who, lambda: me.account)()
    params = {"view_as": "signed_in"} if who == "preview" else {}

    response = ask(signed_in(account), me, **params)

    assert (
        response.content
        == (
            f'{{"code": "{me.public_code}", "partners": ['
            f'{{"partner": {{"code": "{partner.public_code}", '
            '"display_name": "Casey Sample"}, '
            '"matches_played": 6, "wins": 6, "losses": 0}, '
            '{"partner": {"code": null, "display_name": "Inactive player"}, '
            '"matches_played": 1, "wins": 0, "losses": 1}]}'
        ).encode()
    )
    # No Cache-Control among them, unlike the player's own answer. A setting
    # picks the Content Security Policy header's name.
    names = {name for name in response.headers if "Security-Policy" not in name}
    assert names == {
        "Content-Length",
        "Content-Type",
        "Cross-Origin-Opener-Policy",
        "Permissions-Policy",
        "Referrer-Policy",
        "Vary",
        "X-Content-Type-Options",
        "X-Frame-Options",
        "X-Request-ID",
    }
    assert response["Content-Type"] == "application/json; charset=utf-8"
    assert response["Vary"] == "Cookie, origin"


# What the player gets


def compared(response: Any) -> dict[str | None, Any]:
    """``versus_expected`` by the partner's OPEN Code, None for the merged item."""
    return {
        found["partner"]["code"]: found["versus_expected"]
        for found in response.json()["partners"]
    }


def test_the_player_gets_the_mean_difference_with_each_partner(
    me: Player, partner: Player, replay: RatingReplay
) -> None:
    # On team A the difference is 0.25, on team B 1 - 0.5 minus 1 - 0.75.
    for number in range(4):
        reported(together(me, partner, on=DAY + number * ONE_DAY), 0.5, 0.75, replay)
    reported(
        together(me, partner, on=DAY + 4 * ONE_DAY, team=Team.B), 0.75, 0.5, replay
    )

    response = ask(signed_in(me.account), me)

    assert response.json() == {
        "code": me.public_code,
        "partners": [
            {
                "partner": {
                    "code": partner.public_code,
                    "display_name": "Casey Sample",
                },
                "matches_played": 5,
                # The games above are team A's wins.
                "wins": 4,
                "losses": 1,
                "versus_expected": {
                    "matches_compared": 5,
                    "matches_left_out": 0,
                    "minimum": 5,
                    "needed": 0,
                    "average_difference": 0.25,
                    "provisional": False,
                    "demonstration": True,
                },
            }
        ],
    }


def test_the_mean_is_the_one_your_performance_gives(
    me: Player, partner: Player, replay: RatingReplay
) -> None:
    client = signed_in(me.account)
    for number, actual in enumerate((0.61, 0.13, 0.97, 0.29, 0.83, 0.41, 0.57)):
        # Recorded newest first.
        match = together(me, partner, on=DAY - number * ONE_DAY)
        reported(match, 0.37, actual, replay)

    [found] = compared(ask(client, me)).values()
    performance = client.get(
        f"/api/v1/players/{me.public_code}/stats/performance",
        {"format": "doubles", "start_date": "2026-01-01", "end_date": "2026-03-31"},
    ).json()

    assert found["matches_compared"] == performance["matches_compared"] == 7
    assert found["average_difference"] == performance["average_difference"]


def test_the_average_needs_five_compared_matches(
    me: Player, partner: Player, replay: RatingReplay
) -> None:
    client = signed_in(me.account)
    for number in range(4):
        reported(together(me, partner, on=DAY + number * ONE_DAY), 0.5, 0.75, replay)
    # Played, but with nothing stored to compare.
    together(me, partner, on=DAY + 4 * ONE_DAY)

    under = compared(ask(client, me))[partner.public_code]
    reported(together(me, partner, on=DAY + 5 * ONE_DAY), 0.5, 0.25, replay)
    met = compared(ask(client, me))[partner.public_code]

    assert (under["matches_compared"], under["needed"]) == (4, 1)
    assert under["average_difference"] is None
    assert (met["matches_compared"], met["needed"]) == (5, 0)
    assert met["average_difference"] == 0.15


def test_a_match_that_is_not_compared_is_only_counted(
    me: Player, partner: Player, replay: RatingReplay
) -> None:
    def left_out_after(with_inactive_opponent: bool) -> Any:
        other = PlayerFactory.create()
        reported(together(me, other), 0.5, 0.75, replay)
        if with_inactive_opponent:
            gone = PlayerFactory.create()
            opponents = [gone, PlayerFactory.create()]
            # Averaged, this would show: it is far from the other one.
            reported(together(me, other, opponents=opponents), 0.0, 1.0, replay)
            deactivate(gone)
        else:
            together(me, other)
        return compared(ask(signed_in(me.account), me))[other.public_code]

    no_update, inactive_opponent = left_out_after(False), left_out_after(True)

    assert no_update == inactive_opponent
    assert no_update["matches_compared"] == 1
    assert no_update["matches_left_out"] == 1


def test_the_counts_of_two_partners_do_not_mix(
    me: Player, partner: Player, replay: RatingReplay
) -> None:
    other = PlayerFactory.create()
    for number in range(5):
        on = DAY + number * ONE_DAY
        reported(together(me, partner, on=on), 0.5, 0.75, replay)
        reported(together(me, other, on=on), 0.5, 0.25, replay)
    together(me, other)

    response = ask(signed_in(me.account), me)
    found = compared(response)

    assert found[partner.public_code]["average_difference"] == 0.25
    assert found[partner.public_code]["matches_left_out"] == 0
    assert found[other.public_code]["average_difference"] == -0.25
    assert found[other.public_code]["matches_left_out"] == 1
    for item in response.json()["partners"]:
        versus = item["versus_expected"]
        counted = versus["matches_compared"] + versus["matches_left_out"]
        assert item["matches_played"] == counted


def test_the_counts_add_up_when_a_match_counts_between_the_two_reads(
    me: Player,
    partner: Player,
    replay: RatingReplay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reported(together(me, partner), 0.5, 0.75, replay)

    def one_more_first(*args: Any) -> StoredMatches:
        reported(together(me, partner), 0.5, 0.75, replay)
        return own_stored_matches(*args)

    monkeypatch.setattr("apps.ratings.records.own_stored_matches", one_more_first)

    [found] = partner_records(me, me.account, versus_expected=True)

    assert found.record.matches_played == 1
    assert found.versus_expected is not None
    assert len(found.versus_expected.matches) == 1
    assert found.versus_expected.left_out == 0


def test_a_category_row_is_never_used(
    me: Player, partner: Player, replay: RatingReplay
) -> None:
    for number in range(5):
        match = together(
            me,
            partner,
            on=DAY + number * ONE_DAY,
            rating_format=RatingFormat.MIXED_DOUBLES,
        )
        reported(match, 0.5, 0.0, replay, RatingFormat.MIXED_DOUBLES)
        reported(match, 0.5, 0.75, replay)
    only_category = together(me, partner, rating_format=RatingFormat.MIXED_DOUBLES)
    reported(only_category, 0.5, 0.0, replay, RatingFormat.MIXED_DOUBLES)

    response = ask(signed_in(me.account), me)

    found = compared(response)[partner.public_code]
    assert found["average_difference"] == 0.25
    assert (found["matches_compared"], found["matches_left_out"]) == (5, 1)
    assert "mixed" not in response.content.decode()


def test_one_live_update_makes_it_provisional(
    me: Player, partner: Player, replay: RatingReplay
) -> None:
    client = signed_in(me.account)
    reported(together(me, partner), 0.5, 0.75, replay)
    before = compared(ask(client, me))[partner.public_code]
    reported(together(me, partner, on=DAY + ONE_DAY), 0.5, 0.75, None)

    after = compared(ask(client, me))[partner.public_code]

    assert (before["provisional"], after["provisional"]) == (False, True)


@pytest.mark.parametrize(
    ("remove_first", "remove_second", "name"),
    [
        (deactivate, deactivate, "Inactive player"),
        (delete, delete, "Deleted player"),
        (delete, deactivate, "Inactive player"),
    ],
)
def test_hidden_partners_stay_one_last_item_with_nothing_compared(
    me: Player,
    partner: Player,
    replay: RatingReplay,
    remove_first: Callable[[Player], None],
    remove_second: Callable[[Player], None],
    name: str,
) -> None:
    first, second = PlayerFactory.create(), PlayerFactory.create()
    for number in range(5):
        on = DAY + number * ONE_DAY
        reported(together(me, first, on=on), 0.5, 0.75, replay)
    reported(together(me, second, games=LOST), 0.5, 0.25, replay)
    reported(together(me, partner), 0.5, 0.75, replay)
    remove_first(first)
    remove_second(second)

    shown, hidden = ask(signed_in(me.account), me).json()["partners"]

    assert shown["partner"]["code"] == partner.public_code
    assert shown["versus_expected"]["matches_compared"] == 1
    assert hidden == {
        "partner": {"code": None, "display_name": name},
        "matches_played": 6,
        "wins": 5,
        "losses": 1,
        "versus_expected": None,
    }


@pytest.mark.parametrize("first_does_better", [True, False])
def test_the_difference_never_changes_the_order(
    me: Player, replay: RatingReplay, first_does_better: bool
) -> None:
    first, second = sorted(
        (PlayerFactory.create(), PlayerFactory.create()),
        key=lambda found: found.public_code,
    )
    better, worse = (first, second) if first_does_better else (second, first)
    for number in range(5):
        on = DAY + number * ONE_DAY
        reported(together(me, better, on=on), 0.5, 0.75, replay)
        reported(together(me, worse, on=on), 0.5, 0.25, replay)

    found = compared(ask(signed_in(me.account), me))

    assert list(found) == [first.public_code, second.public_code]
    assert found[better.public_code]["average_difference"] == 0.25
    assert found[worse.public_code]["average_difference"] == -0.25


@pytest.mark.parametrize("matches", [0, 1])
def test_your_own_answer_is_not_stored(
    me: Player, partner: Player, matches: int
) -> None:
    for _ in range(matches):
        together(me, partner)

    response = ask(signed_in(me.account), me)

    assert "no-store" in response["Cache-Control"]


# The reads


def test_partner_records_compare_nothing_unless_asked(
    me: Player, partner: Player, replay: RatingReplay
) -> None:
    reported(together(me, partner), 0.5, 0.75, replay)

    [found] = partner_records(me, me.account)

    assert found.versus_expected is None


@pytest.mark.parametrize(("versus_expected", "queries"), [(False, 1), (True, 2)])
def test_the_read_takes_a_fixed_number_of_queries(
    me: Player,
    partner: Player,
    replay: RatingReplay,
    django_assert_num_queries: DjangoAssertNumQueries,
    versus_expected: bool,
    queries: int,
) -> None:
    viewer = me.account
    reported(together(me, partner), 0.5, 0.75, replay)
    with django_assert_num_queries(queries):
        assert len(partner_records(me, viewer, versus_expected=versus_expected)) == 1
    for _ in range(3):
        reported(together(me, PlayerFactory.create()), 0.5, 0.75, replay)
        reported(together(me, partner), 0.5, 0.75, replay)

    with django_assert_num_queries(queries):
        assert len(partner_records(me, viewer, versus_expected=versus_expected)) == 4


def test_a_request_takes_the_same_queries_however_many_matches(
    me: Player, partner: Player, replay: RatingReplay
) -> None:
    def queries(**params: str) -> int:
        with CaptureQueriesContext(connection) as captured:
            ask(client, me, **params)
        return len(captured.captured_queries)

    client = signed_in(me.account)
    reported(together(me, partner), 0.5, 0.75, replay)
    ask(client, me)
    own = queries()
    # The preview also looks up the caller's own Player (``read_viewer``).
    preview = queries(view_as="signed_in")
    for _ in range(3):
        reported(together(me, PlayerFactory.create()), 0.5, 0.75, replay)

    assert own == preview
    assert (queries(), queries(view_as="signed_in")) == (own, preview)
