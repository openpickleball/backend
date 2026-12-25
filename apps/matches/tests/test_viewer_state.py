"""Each match's one state from the viewer's side (#423). Made-up data only.

``MatchOut.viewer_state`` picks one ``MyMatchState`` per match, in the
order voided, disputed, needs-you, on-hold, waiting, confirmed, from the
same conditions as ``list_my_matches``' ``show`` filter, and is null for a
viewer who did not play in the match. It is computed in SQL.
"""

from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from pytest_django import DjangoAssertNumQueries

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import ClubFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    FlagReason,
    Match,
    MatchFlag,
    MatchParticipant,
    MatchStatus,
    Team,
)
from apps.matches.schemas import match_out, with_match_details
from apps.matches.tests.factories import DoublesMatchFactory, confirm_both_teams
from apps.matches.workflow import (
    VIEWER_STATE_PRIORITY,
    MyMatchState,
    _state_filter,
    confirm_match,
    my_matches,
    vouch_for_match,
    vouchable_holds,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

PLAYED_ON = date(2026, 5, 1)


def _players(count: int = 4) -> list[Player]:
    return [PlayerFactory.create() for _ in range(count)]


def _match(
    players: list[Player],
    status: str = MatchStatus.CONFIRMED,
    played_on: date = PLAYED_ON,
    **kwargs: object,
) -> Match:
    """A doubles match: the first two players against the last two."""
    match: Match = DoublesMatchFactory.create(
        participants=False, played_on=played_on, status=status, **kwargs
    )
    for index, player in enumerate(players):
        MatchParticipant.objects.create(
            match=match, player=player, team=Team.A if index < 2 else Team.B
        )
    if status == MatchStatus.CONFIRMED:
        confirm_both_teams(match)
    return match


def _hold(held: Match, other: Match) -> None:
    MatchFlag.objects.create(
        match=other, duplicate_of=held, reason=FlagReason.POSSIBLE_DUPLICATE
    )


def _meets(player: Player, match: Match, state: MyMatchState) -> bool:
    """Whether ``match`` meets ``state``'s conditions for ``player``,
    before the priority order picks one state."""
    return Match.objects.filter(_state_filter(player, state), pk=match.pk).exists()


def _state(match: Match, viewer: "_User | None") -> MyMatchState | None:
    loaded = with_match_details(Match.objects.filter(pk=match.pk), viewer).get()
    return match_out(loaded, viewer).viewer_state


def test_the_priority_order() -> None:
    assert VIEWER_STATE_PRIORITY == (
        MyMatchState.VOIDED,
        MyMatchState.DISPUTED,
        MyMatchState.NEEDS_YOU,
        MyMatchState.ON_HOLD,
        MyMatchState.WAITING,
        MyMatchState.CONFIRMED,
    )
    assert set(VIEWER_STATE_PRIORITY) == set(MyMatchState)


def test_one_state_per_status() -> None:
    players = _players()
    confirmed = _match(players)
    disputed = _match(players, MatchStatus.DISPUTED)
    voided = _match(players, MatchStatus.VOIDED)
    pending = _match(players, MatchStatus.PENDING)
    waiting = _match(players, MatchStatus.PENDING)
    confirm_match(waiting, actor=players[0].account)
    viewer = players[1].account

    assert _state(confirmed, viewer) == MyMatchState.CONFIRMED
    assert _state(disputed, viewer) == MyMatchState.DISPUTED
    assert _state(voided, viewer) == MyMatchState.VOIDED
    assert _state(pending, viewer) == MyMatchState.NEEDS_YOU
    assert _state(waiting, viewer) == MyMatchState.WAITING
    # The other team has not confirmed it: it needs them.
    assert _state(waiting, players[2].account) == MyMatchState.NEEDS_YOU


def test_a_held_self_reported_match_needs_you_until_your_team_vouches() -> None:
    players = _players()
    held = _match(players)
    _hold(held, _match(players))

    assert _state(held, players[0].account) == MyMatchState.NEEDS_YOU

    vouch_for_match(held, actor=players[1].account)

    # Team A vouched; team B still needs to.
    assert _state(held, players[0].account) == MyMatchState.ON_HOLD
    assert _state(held, players[2].account) == MyMatchState.NEEDS_YOU


def test_a_held_match_you_cannot_vouch_for_is_on_hold() -> None:
    players = _players()
    event = EventFactory.create(organizer=verified_organizer())
    held_event = _match(players, event=event)
    _hold(held_event, _match(players, event=event))
    held_club = _match(players, club=ClubFactory.create())
    _hold(held_club, _match(players))

    assert _state(held_event, players[0].account) == MyMatchState.ON_HOLD
    assert _state(held_club, players[0].account) == MyMatchState.ON_HOLD


def test_a_held_trial_match_needs_you() -> None:
    players = _players()
    event = EventFactory.create(organizer=verified_organizer())
    held = _match(players, event=event, organizer_trial=True)
    _hold(held, _match(players, event=event, organizer_trial=True))

    assert _state(held, players[0].account) == MyMatchState.NEEDS_YOU


def test_voided_wins_over_a_hold() -> None:
    players = _players()
    voided = _match(players, MatchStatus.VOIDED)
    _hold(voided, _match(players))

    assert _state(voided, players[0].account) == MyMatchState.VOIDED


def test_disputed_wins_over_needs_you_and_on_hold() -> None:
    players = _players()
    disputed = _match(players, MatchStatus.DISPUTED)
    _hold(disputed, _match(players))

    assert _meets(players[0], disputed, MyMatchState.NEEDS_YOU)
    assert _meets(players[0], disputed, MyMatchState.ON_HOLD)
    assert _state(disputed, players[0].account) == MyMatchState.DISPUTED


def test_on_hold_wins_over_waiting() -> None:
    players = _players()
    event = EventFactory.create(organizer=verified_organizer())
    pending = _match(players, MatchStatus.PENDING, event=event)
    _hold(pending, _match(players, event=event))
    confirm_match(pending, actor=players[0].account)

    assert _meets(players[0], pending, MyMatchState.WAITING)
    assert _state(pending, players[0].account) == MyMatchState.ON_HOLD


def test_needs_you_wins_over_on_hold_for_a_pending_held_match() -> None:
    players = _players()
    event = EventFactory.create(organizer=verified_organizer())
    pending = _match(players, MatchStatus.PENDING, event=event)
    _hold(pending, _match(players, event=event))

    # Nobody on the team confirmed it, though nobody can vouch for it.
    assert _state(pending, players[0].account) == MyMatchState.NEEDS_YOU


def test_null_for_anyone_who_did_not_play() -> None:
    players = _players()
    others = _players()
    match = _match(players, MatchStatus.VOIDED)
    _match(others, MatchStatus.PENDING)

    assert _state(match, others[0].account) is None
    assert _state(match, UserFactory.create()) is None
    assert _state(match, None) is None


def test_the_state_is_the_first_state_whose_conditions_the_match_meets() -> None:
    """Every match a player played in, of many kinds, has exactly the
    first state in priority order whose conditions it meets, and the
    ``show`` value of that state, and no other, lists it (#445)."""
    p = _players(8)
    event = EventFactory.create(organizer=verified_organizer())
    trial = {"event": event, "organizer_trial": True}
    built: list[Match] = []
    for status in MatchStatus.values:
        for kwargs in ({}, {"event": event}, trial):
            if status == MatchStatus.DISPUTED and kwargs:
                continue
            plain = _match(p[0:4], status, **kwargs)
            held = _match(p[0:4], status, **kwargs)
            _hold(held, _match(p[0:4], MatchStatus.CONFIRMED, **kwargs))
            built += [plain, held]
    # Team A confirms every other pending match, held ones included, and
    # vouches for every other held match it may vouch for.
    pending = [m for m in built if m.status == MatchStatus.PENDING]
    for match in pending[::2]:
        confirm_match(match, actor=p[0].account)
    for match in vouchable_holds(p[0].account).order_by("pk")[::2]:
        vouch_for_match(match, actor=p[1].account)
    # Mixed lineups, so one player's team differs between matches.
    swapped = _match([p[0], p[4], p[2], p[5]], MatchStatus.PENDING)
    confirm_match(swapped, actor=p[2].account)
    built.append(swapped)

    checked = 0
    for player in [*p[0:6], *_players(1)]:
        listed = {
            state: set(
                Match.objects.filter(_state_filter(player, state)).values_list(
                    "pk", flat=True
                )
            )
            for state in MyMatchState
        }
        shown = {
            state: set(my_matches(player, [state]).values_list("pk", flat=True))
            for state in MyMatchState
        }
        played = set(
            Match.objects.filter(participants__player=player).values_list(
                "pk", flat=True
            )
        )
        for match in Match.objects.all():
            expected = (
                next(
                    (s for s in VIEWER_STATE_PRIORITY if match.pk in listed[s]),
                    None,
                )
                if match.pk in played
                else None
            )
            if match.pk in played:
                assert expected is not None
                assert {s for s in MyMatchState if match.pk in shown[s]} == {expected}
                checked += 1
            assert _state(match, player.account) == expected, (match.pk, player.pk)
    assert checked > 40


def test_reading_the_state_adds_no_query(
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    players = _players()
    held = _match(players)
    _hold(held, _match(players))
    loaded = with_match_details(
        Match.objects.filter(pk=held.pk), players[0].account
    ).get()

    with django_assert_num_queries(0):
        out = match_out(loaded, players[0].account)

    assert out.viewer_state == MyMatchState.NEEDS_YOU


# The API.

LIST = "/api/v1/me/matches"


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def test_every_match_response_carries_the_state() -> None:
    players = _players()
    pending = _match(players, MatchStatus.PENDING)
    confirmed = _match(players, played_on=PLAYED_ON + timedelta(days=1))
    client = signed_in(players[0].account)

    items = client.get(LIST).json()["items"]
    assert {item["code"]: item["viewer_state"] for item in items} == {
        pending.public_code: "needs-you",
        confirmed.public_code: "confirmed",
    }
    one = client.get(f"/api/v1/matches/{pending.public_code}").json()
    assert one["viewer_state"] == "needs-you"
    confirmed_now = client.post(f"/api/v1/matches/{pending.public_code}/confirm")
    assert confirmed_now.json()["viewer_state"] == "waiting"


def test_filtered_and_other_lists_carry_the_same_state() -> None:
    players = _players()
    held = _match(players)
    _hold(held, _match(players, MatchStatus.PENDING))
    client = signed_in(players[0].account)

    def states(path: str) -> dict[str, str]:
        response = client.get(path)
        assert response.status_code == 200, response.content
        items = response.json()["items"]
        return {
            (item.get("match") or item)["code"]: (item.get("match") or item)[
                "viewer_state"
            ]
            for item in items
        }

    everything = states(LIST)
    assert everything[held.public_code] == "needs-you"
    # Both are needs-you, so the filters for the states they also meet
    # list neither (#445).
    assert states(f"{LIST}?show=on-hold&show=confirmed&show=waiting") == {}
    assert states(f"{LIST}?show=needs-you") == everything
    awaiting = states(f"{LIST}/awaiting-confirmation")
    holds = states(f"{LIST}/holds")
    assert awaiting
    assert all(everything[code] == s for code, s in awaiting.items())
    assert holds
    assert all(everything[code] == s for code, s in holds.items())


def test_another_players_history_shows_null() -> None:
    players = _players()
    match = _match(players)
    viewer = PlayerFactory.create()

    response = signed_in(viewer.account).get(
        f"/api/v1/players/{players[0].public_code}/matches"
    )

    assert response.status_code == 200, response.content
    items = response.json()["items"]
    assert [item["code"] for item in items] == [match.public_code]
    assert items[0]["viewer_state"] is None


def _page_queries(player: Player, limit: int) -> int:
    client = signed_in(player.account)
    with CaptureQueriesContext(connection) as queries:
        response = client.get(f"{LIST}?limit={limit}")
    assert response.status_code == 200
    assert len(response.json()["items"]) == limit
    return len(queries)


def test_the_query_count_does_not_grow_with_the_page_size() -> None:
    players = _players()
    for n in range(12):
        played_on = PLAYED_ON + timedelta(days=n)
        _match(players, MatchStatus.PENDING, played_on)
        held = _match(players, MatchStatus.CONFIRMED, played_on)
        _hold(held, _match(players, MatchStatus.DISPUTED, played_on))

    assert _page_queries(players[0], 2) == _page_queries(players[0], 30)


def test_the_state_is_documented_as_a_nullable_my_match_state() -> None:
    from config.api import api

    schema = api.get_openapi_schema()
    field = schema["components"]["schemas"]["MatchOut"]["properties"]["viewer_state"]
    refs = [option.get("$ref", "") for option in field["anyOf"]]
    assert any(ref.endswith("/MyMatchState") for ref in refs)
    assert {"type": "null"} in field["anyOf"]
    assert "viewer_state" in schema["components"]["schemas"]["MatchOut"]["required"]
