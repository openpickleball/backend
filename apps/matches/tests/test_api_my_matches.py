"""The signed-in player's matches, filtered by state (#338).

``GET /api/v1/me/matches`` lists the matches the signed-in Account's
Player played in, newest first, filtered by any of the ``show`` values.
Made-up data only.
"""

from datetime import date, timedelta
from typing import Any

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import MemberRole
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    FlagReason,
    Match,
    MatchFlag,
    MatchParticipant,
    MatchStatus,
    Team,
)
from apps.matches.tests.factories import DoublesMatchFactory
from apps.matches.workflow import confirm_match, vouchable_holds
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from config.api import api

pytestmark = pytest.mark.django_db

LIST = "/api/v1/me/matches"
FIRST_DAY = date(2026, 5, 1)


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


def _match(
    players: list[Player],
    status: str = MatchStatus.CONFIRMED,
    played_on: date = FIRST_DAY,
    **kwargs: object,
) -> Match:
    match: Match = DoublesMatchFactory.create(
        participants=False, played_on=played_on, status=status, **kwargs
    )
    for index, player in enumerate(players):
        MatchParticipant.objects.create(
            match=match, player=player, team=Team.A if index < 2 else Team.B
        )
    return match


def _hold(match: Match, other: Match) -> None:
    MatchFlag.objects.create(
        match=other, duplicate_of=match, reason=FlagReason.POSSIBLE_DUPLICATE
    )


def _codes(response: Any) -> list[str]:
    assert response.status_code == 200, response.content
    return [item["code"] for item in response.json()["items"]]


@pytest.fixture
def players() -> list[Player]:
    return _players()


@pytest.fixture
def ledger(players: list[Player]) -> dict[str, Match]:
    """One match of each kind, a day apart, newest last."""
    day = iter(FIRST_DAY + timedelta(days=n) for n in range(10))
    matches = {
        "needs_you": _match(players, MatchStatus.PENDING, next(day)),
        "waiting": _match(players, MatchStatus.PENDING, next(day)),
        "disputed": _match(players, MatchStatus.DISPUTED, next(day)),
        "confirmed": _match(players, MatchStatus.CONFIRMED, next(day)),
        "voided": _match(players, MatchStatus.VOIDED, next(day)),
        "held": _match(players, MatchStatus.CONFIRMED, next(day)),
    }
    confirm_match(matches["waiting"], actor=players[0].account)
    # A pending duplicate of the held match, so it is needs-you too.
    matches["holder"] = _match(players, MatchStatus.PENDING, next(day))
    _hold(matches["held"], matches["holder"])
    # A held Event match and its holder: nobody vouches for them at the
    # player level, so both are on-hold (and confirmed).
    event = EventFactory.create(organizer=verified_organizer())
    matches["event_held"] = _match(
        players, MatchStatus.CONFIRMED, next(day), event=event
    )
    matches["event_holder"] = _match(
        players, MatchStatus.CONFIRMED, next(day), event=event
    )
    _hold(matches["event_held"], matches["event_holder"])
    return matches


def _expect(ledger: dict[str, Match], *names: str) -> list[str]:
    """The codes of ``names``, newest first."""
    picked = sorted(
        (ledger[name] for name in names), key=lambda m: m.played_on, reverse=True
    )
    return [match.public_code for match in picked]


def test_no_show_lists_every_own_match_newest_first(
    players: list[Player], ledger: dict[str, Match]
) -> None:
    response = signed_in(players[0].account).get(LIST)

    assert _codes(response) == _expect(ledger, *ledger)
    assert response.json()["count"] == len(ledger)


def test_one_value(players: list[Player], ledger: dict[str, Match]) -> None:
    client = signed_in(players[0].account)

    assert _codes(client.get(LIST, {"show": "waiting"})) == _expect(ledger, "waiting")
    assert _codes(client.get(LIST, {"show": "disputed"})) == _expect(ledger, "disputed")
    assert _codes(client.get(LIST, {"show": "voided"})) == _expect(ledger, "voided")
    # held and holder are on hold too, but they need you first (#445).
    assert _codes(client.get(LIST, {"show": "on-hold"})) == _expect(
        ledger, "event_held", "event_holder"
    )
    assert _codes(client.get(LIST, {"show": "confirmed"})) == _expect(
        ledger, "confirmed"
    )
    assert _codes(client.get(LIST, {"show": "needs-you"})) == _expect(
        ledger, "needs_you", "held", "holder"
    )


def test_the_same_match_waits_for_one_team_and_needs_the_other(
    players: list[Player], ledger: dict[str, Match]
) -> None:
    waiting = ledger["waiting"].public_code

    assert waiting in _codes(
        signed_in(players[2].account).get(LIST + "?show=needs-you")
    )
    assert waiting not in _codes(
        signed_in(players[2].account).get(LIST + "?show=waiting")
    )


def test_several_values_combine_as_any_of_with_a_true_count(
    players: list[Player], ledger: dict[str, Match]
) -> None:
    # held meets needs-you, on-hold, and confirmed: listed and counted once.
    response = signed_in(players[0].account).get(
        LIST + "?show=needs-you&show=on-hold&show=confirmed"
    )

    assert _codes(response) == _expect(
        ledger, "needs_you", "held", "holder", "confirmed", "event_held", "event_holder"
    )
    assert response.json()["count"] == 6


def test_limit_and_offset_page_the_combined_list(
    players: list[Player], ledger: dict[str, Match]
) -> None:
    client = signed_in(players[0].account)
    query = LIST + "?show=needs-you&show=confirmed&show=disputed&limit=2"
    expected = _expect(ledger, "needs_you", "held", "holder", "confirmed", "disputed")

    first = client.get(query)
    second = client.get(query + "&offset=2")
    third = client.get(query + "&offset=4")

    assert first.json()["count"] == second.json()["count"] == 5
    assert _codes(first) + _codes(second) + _codes(third) == expected


def test_each_value_lists_only_matches_tagged_with_it(
    players: list[Player], ledger: dict[str, Match]
) -> None:
    """#445: every row a value lists carries that value as its
    viewer_state, and all six values, paged, list every match once."""
    client = signed_in(players[0].account)
    everything = {
        item["code"]: item["viewer_state"] for item in client.get(LIST).json()["items"]
    }
    for state in ("needs-you", "waiting", "disputed", "on-hold", "confirmed", "voided"):
        items = client.get(LIST, {"show": state}).json()["items"]
        assert {item["code"] for item in items} == {
            code for code, tag in everything.items() if tag == state
        }
        assert all(item["viewer_state"] == state for item in items)

    query = (
        LIST + "?show=needs-you&show=waiting&show=disputed&show=on-hold"
        "&show=confirmed&show=voided&limit=3"
    )
    pages = [client.get(f"{query}&offset={offset}") for offset in range(0, 12, 3)]
    assert all(page.json()["count"] == len(ledger) for page in pages)
    listed = [code for page in pages for code in _codes(page)]
    assert listed == _expect(ledger, *ledger)


def test_an_unknown_value_is_a_422_that_does_not_echo_it(
    players: list[Player],
) -> None:
    sent = "made-up-state-zq"
    response = signed_in(players[0].account).get(LIST + f"?show=disputed&show={sent}")

    assert response.status_code == 422
    assert sent not in response.content.decode()


def test_an_empty_show_value_is_a_422(players: list[Player]) -> None:
    response = signed_in(players[0].account).get(LIST + "?show=")

    assert response.status_code == 422
    body = response.json()
    assert [error["field"] for error in body["errors"]] == ["query.filters.show.0"]
    assert "input" not in body["errors"][0]


def test_another_players_matches_never_appear(players: list[Player]) -> None:
    others = _players()
    _match(others, MatchStatus.PENDING)
    held = _match(others)
    _hold(held, _match(others))

    for show in ("", "?show=needs-you&show=on-hold&show=confirmed&show=waiting"):
        assert _codes(signed_in(players[0].account).get(LIST + show)) == []


def test_an_organizer_members_unplayed_event_matches_never_appear() -> None:
    # A verified Organizer whose trial has ended, and a member with MFA
    # (the factory enrolls one): the member may vouch for the held match.
    event = EventFactory.create(organizer=verified_organizer())
    member = PlayerFactory.create()
    OrganizerMemberFactory.create(
        organizer=event.organizer, account=member.account, role=MemberRole.ADMIN
    )
    others = _players()
    held = _match(others, event=event)
    _hold(held, _match(others, event=event))
    _match(others, MatchStatus.DISPUTED, event=event)

    assert held.pk in set(vouchable_holds(member.account).values_list("pk", flat=True))
    client = signed_in(member.account)
    assert _codes(client.get(LIST)) == []
    assert _codes(client.get(LIST + "?show=on-hold&show=needs-you")) == []


def test_an_account_with_no_player_gets_an_empty_page() -> None:
    response = signed_in(UserFactory.create()).get(LIST + "?show=needs-you")

    assert response.status_code == 200
    assert response.json() == {"items": [], "count": 0}


def test_signed_out_gets_401() -> None:
    response = Client().get(LIST)

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


def _page_queries(player: Player) -> int:
    client = signed_in(player.account)
    with CaptureQueriesContext(connection) as queries:
        response = client.get(
            LIST + "?show=needs-you&show=waiting&show=on-hold&limit=2"
        )
    assert response.status_code == 200
    assert len(response.json()["items"]) == 2
    return len(queries)


def test_the_query_count_does_not_grow_with_the_matches(
    players: list[Player],
) -> None:
    def add(days: range) -> None:
        for n in days:
            played_on = FIRST_DAY + timedelta(days=n)
            _match(players, MatchStatus.PENDING, played_on)
            held = _match(players, MatchStatus.CONFIRMED, played_on)
            _hold(held, _match(players, MatchStatus.CONFIRMED, played_on))

    add(range(2))
    few = _page_queries(players[0])
    add(range(2, 12))

    assert _page_queries(players[0]) == few


def test_the_operation_is_documented_with_a_repeated_show_parameter() -> None:
    schema = api.get_openapi_schema()
    operation = schema["paths"]["/api/v1/me/matches"]["get"]

    assert operation["operationId"] == "list_my_matches"
    show = next(p for p in operation["parameters"] if p["name"] == "show")
    assert show["in"] == "query"
    assert show["required"] is False
    assert show["schema"]["type"] == "array"
    items = show["schema"]["items"]
    if "$ref" in items:
        items = schema["components"]["schemas"][items["$ref"].rsplit("/", 1)[-1]]
    assert items["title"] == "MyMatchState"
    assert items["enum"] == [
        "needs-you",
        "waiting",
        "disputed",
        "on-hold",
        "confirmed",
        "voided",
    ]
    assert show["required"] is False
