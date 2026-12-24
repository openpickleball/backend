"""The event recap at /api/v1/me/insights/recap/events/{code} (#782).

A signed-in Account's own Player only: their counted matches of one Event,
counted as in the season recap (``test_recap_api.py``), with no rating. An
Event they have no counted match in is answered like one that does not
exist. Made-up data only.
"""

import secrets
from collections.abc import Iterator
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.tests.factories import UserFactory
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.insights.recap import event_recap
from apps.insights.tests.test_recap_api import EVEN, LOST, play, rated, signed_in
from apps.matches.models import FlagReason, Match, MatchFlag, MatchStatus, Team
from apps.matches.tests.factories import raw_update
from apps.partners.scopes import Scope
from apps.partners.tests.factories import approved_application
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate

if TYPE_CHECKING:
    from pytest_django import DjangoAssertNumQueries

pytestmark = pytest.mark.django_db

ROOT = "/api/v1/me/insights/recap/events/"
DAY = date(2026, 9, 10)
ONE_DAY = timedelta(days=1)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The throttles' counters live in the cache.
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def me() -> Player:
    return PlayerFactory.create()


@pytest.fixture
def client(me: Player) -> Client:
    return signed_in(me.account)


@pytest.fixture
def event() -> Event:
    return EventFactory.create(name="Made-up Autumn Open")


def ask(client: Client, code: str) -> Any:
    return client.get(f"{ROOT}{code}")


def recap(client: Client, event: Event) -> dict[str, Any]:
    response = ask(client, event.public_code)
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


# The operation


def test_the_operation_is_get_my_event_recap() -> None:
    from config.api import api

    operation = api.get_openapi_schema()["paths"][f"{ROOT}{{code}}"]["get"]
    assert operation["operationId"] == "get_my_event_recap"
    assert operation["tags"] == ["insights"]
    assert [p["name"] for p in operation["parameters"]] == ["code"]
    assert {200, 404} <= set(operation["responses"])


# The counts


def test_an_event_is_summed_up_over_singles_and_doubles(
    client: Client, me: Player, event: Event
) -> None:
    partner = PlayerFactory.create()
    play(me, event=event, games=((11, 9), (9, 11), (11, 8)), on=DAY)
    play(me, event=event, games=((9, 11),), partner=partner, team=Team.B, on=DAY)
    play(me, event=event, partner=partner, on=DAY + ONE_DAY)
    play(me, event=event, doubles=True, on=DAY + ONE_DAY)
    play(me, event=event, games=((12, 10), (5, 11), (3, 11)), on=DAY + 2 * ONE_DAY)
    rated(me, DAY + 2 * ONE_DAY, 2)

    # Close: 11-9 won, 9-11 lost, 9-11 won from team B, 12-10 won.
    assert recap(client, event) == {
        "event": {"code": event.public_code, "name": "Made-up Autumn Open"},
        "state": "ready",
        "minimum": 2,
        "needed": 0,
        "matches_played": 5,
        "days_played": 3,
        "best_win_streak": 4,
        "close_games": {"won": 3, "lost": 1},
        "partner": {"matches_together": 2, "doubles_matches": 3},
    }


def test_only_matches_that_name_the_event_count(
    client: Client, me: Player, event: Event
) -> None:
    partner = PlayerFactory.create()
    play(me, event=event, doubles=True, on=DAY)
    play(me, event=event, games=LOST, on=DAY)
    play(me, event=EventFactory.create(), partner=partner, on=DAY)
    play(me, partner=partner, on=DAY)
    play(me, event_label=event.name, partner=partner, on=DAY)

    body = recap(client, event)

    assert body["matches_played"] == 2
    assert body["best_win_streak"] == 1
    assert body["partner"] == {"matches_together": 1, "doubles_matches": 1}


def test_the_matches_count_whatever_their_dates(
    client: Client, me: Player, event: Event
) -> None:
    for day in (date(2025, 12, 31), date(2026, 1, 1), date(2026, 9, 10)):
        play(me, event=event, on=day)

    body = recap(client, event)

    assert (body["matches_played"], body["days_played"]) == (3, 3)
    assert body["best_win_streak"] == 3


def test_no_other_player_is_named(client: Client, me: Player, event: Event) -> None:
    partner = PlayerFactory.create()
    matches = [play(me, event=event, partner=partner, on=DAY) for _ in range(3)]

    response = ask(client, event.public_code)

    body = response.json()
    assert body["state"] == "ready"
    assert set(body["event"]) == {"code", "name"}
    assert set(body["partner"]) == {"matches_together", "doubles_matches"}
    text = response.content.decode()
    assert event.organizer.public_code not in text
    for match in matches:
        assert match.public_code not in text
        for one in match.participants.select_related("player"):
            assert one.player.public_code not in text
            assert one.player.display_name not in text


# How much there is to show


def test_one_match_is_sparse(client: Client, me: Player, event: Event) -> None:
    play(me, event=event, on=DAY)

    assert recap(client, event) == {
        "event": {"code": event.public_code, "name": event.name},
        "state": "sparse",
        "minimum": 2,
        "needed": 1,
        "matches_played": 1,
        "days_played": 1,
        "best_win_streak": 1,
        "close_games": {"won": 0, "lost": 0},
        "partner": None,
    }


@pytest.mark.parametrize(("played", "state"), [(1, "sparse"), (2, "ready")])
def test_no_rating_is_read(
    client: Client, me: Player, event: Event, played: int, state: str
) -> None:
    for _ in range(played):
        play(me, event=event, on=DAY)
    rated(me, DAY, played)

    with CaptureQueriesContext(connection) as queries:
        body = recap(client, event)

    assert body["state"] == state
    assert "ratings" not in body
    assert not any("ratings_" in query["sql"] for query in queries.captured_queries)


# Counted matches only


def hold(match: Match, me: Player) -> None:
    """Hold ``match`` and a second one of ``me`` in its Event as duplicates."""
    MatchFlag.objects.create(
        match=match,
        reason=FlagReason.POSSIBLE_DUPLICATE,
        duplicate_of=play(me, event=match.event, on=match.played_on),
    )


@pytest.mark.parametrize("left_out", ["pending", "disputed", "voided", "held"])
def test_a_match_that_does_not_count_is_left_out_everywhere(
    client: Client, me: Player, event: Event, left_out: str
) -> None:
    for offset in range(2):
        play(me, event=event, on=DAY + offset * ONE_DAY)
    before = recap(client, event)
    extra = play(me, event=event, games=((11, 9),), doubles=True, on=DAY + 2 * ONE_DAY)
    assert recap(client, event)["matches_played"] == 3

    if left_out == "held":
        hold(extra, me)
    else:
        raw_update(extra, status=MatchStatus(left_out))

    assert recap(client, event) == before


# An Event with no counted match of the player


def test_every_event_without_a_counted_match_gets_the_same_404(
    client: Client, me: Player, event: Event
) -> None:
    unknown = generate(CodeType.EVENT)
    answers = {"unknown": ask(client, unknown), "malformed": ask(client, "nonsense")}
    answers["a player's code"] = ask(client, me.public_code)
    answers["never played"] = ask(client, event.public_code)
    for status in (MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED):
        uncounted = EventFactory.create()
        play(me, event=uncounted, on=DAY, status=status)
        answers[status.value] = ask(client, uncounted.public_code)
    held = EventFactory.create()
    hold(play(me, event=held, on=DAY), me)
    answers["held"] = ask(client, held.public_code)
    others = EventFactory.create()
    play(PlayerFactory.create(), event=others, on=DAY)
    answers["others played"] = ask(client, others.public_code)
    answers["no player"] = ask(signed_in(UserFactory.create()), others.public_code)

    assert {name: answer.status_code for name, answer in answers.items()} == (
        dict.fromkeys(answers, 404)
    )
    assert len({answer.content for answer in answers.values()}) == 1


# Queries


def test_the_service_queries_do_not_grow_with_matches(
    me: Player, event: Event, django_assert_num_queries: "DjangoAssertNumQueries"
) -> None:
    partner = PlayerFactory.create()
    for _ in range(2):
        play(me, event=event, partner=partner, on=DAY)
    # The matches, the partner, and the Event.
    with django_assert_num_queries(3):
        found = event_recap(me.account, event.public_code)
    assert found is not None
    assert found.matches_played == 2

    for _ in range(6):
        play(me, event=event, partner=partner, games=EVEN, on=DAY + ONE_DAY)
    with django_assert_num_queries(3):
        found = event_recap(me.account, event.public_code)
    assert found is not None
    assert found.matches_played == 8


def test_no_counted_match_takes_one_query_whether_the_event_exists_or_not(
    me: Player, event: Event, django_assert_num_queries: "DjangoAssertNumQueries"
) -> None:
    pending = EventFactory.create()
    play(me, event=pending, on=DAY, status=MatchStatus.PENDING)
    for code in (
        generate(CodeType.EVENT),
        event.public_code,
        pending.public_code,
    ):
        with django_assert_num_queries(1):
            assert event_recap(me.account, code) is None


# Who may ask


def test_an_answer_is_not_stored(client: Client, me: Player, event: Event) -> None:
    play(me, event=event, on=DAY)

    response = ask(client, event.public_code)

    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]


def test_a_signed_out_request_gets_401(me: Player, event: Event) -> None:
    play(me, event=event, on=DAY)

    assert ask(Client(), event.public_code).status_code == 401


def test_an_inactive_account_gets_401(client: Client, me: Player, event: Event) -> None:
    play(me, event=event, on=DAY)
    assert ask(client, event.public_code).status_code == 200
    me.account.is_active = False
    me.account.save(update_fields=["is_active"])

    assert ask(client, event.public_code).status_code == 401


def test_a_partner_token_gets_401(me: Player, event: Event) -> None:
    play(me, event=event, on=DAY)
    raw = secrets.token_urlsafe(32)
    token = get_access_token_model()(
        application=approved_application(),
        scope=" ".join(Scope),
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()

    response = Client().get(
        f"{ROOT}{event.public_code}", headers={"Authorization": f"Bearer {raw}"}
    )

    assert response.status_code == 401
