"""The void dispute operations and ``MatchOut.void_dispute`` (#586, ADR 0131).

A player disputes the Organizer's void of a match they played in and may
withdraw that; a member who may settle it upholds the void, restores the
match, or corrects it. Anyone else gets the same 404 as an unknown code.
Made-up data only.
"""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    Match,
    MatchFormat,
    MatchStatus,
    MatchType,
    SubmissionBatch,
    VoidDispute,
)
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import (
    direct_application,
    end_direct_trial_for_test,
    void_for_test,
)
from apps.matches.tests.test_organizer_event_matches import signed_in
from apps.matches.tests.void_dispute_builders import (
    REASON,
    age_disputes,
    back_to_trial,
    event_match,
    member_of,
    organizer_void,
    unverify,
)
from apps.matches.workflow import (
    dispute_void,
    edit_match,
    expire_disputes_and_holds,
    void_match,
    void_submission_batch,
)
from apps.partners.tests.factories import approved_application
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from config.api import api

pytestmark = pytest.mark.django_db

MINE = "/api/v1/me/matches/void-disputes"
ORGANIZER = "/api/v1/me/matches/organizer-void-disputes"
UNKNOWN_MATCH = "M-0000-0000-0000"
SETTLING = ["resolve", "correction"]


@pytest.fixture
def member(event: Event) -> User:
    return member_of(event)


@pytest.fixture
def voided(event: Event, players: list[Player], member: User) -> Match:
    return organizer_void(event_match(event, players, member), member)


@pytest.fixture
def disputed(voided: Match, players: list[Player]) -> Match:
    return dispute_void(voided, actor=players[0].account)


def _post(client: Client, code: str, step: str = "", body: Any = None) -> Any:
    path = f"/api/v1/matches/{code}/void-dispute" + (f"/{step}" if step else "")
    if body is None:
        return client.post(path)
    return client.post(path, body, content_type="application/json")


def _resolve(client: Client, match: Match, outcome: str, reason: str = REASON) -> Any:
    return _post(
        client, match.public_code, "resolve", {"outcome": outcome, "reason": reason}
    )


def _correction(players: list[Player], **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "format": "doubles",
        "played_on": "2026-06-01",
        "team_a": [p.public_code for p in players[:2]],
        "team_b": [p.public_code for p in players[2:4]],
        "games": [{"team_a": 11, "team_b": 3}, {"team_a": 11, "team_b": 5}],
        "reason": REASON,
    }
    body.update(overrides)
    return body


def _settle(client: Client, code: str, step: str, players: list[Player]) -> Any:
    body: dict[str, Any] = (
        {"outcome": "restored", "reason": REASON}
        if step == "resolve"
        else _correction(players)
    )
    return _post(client, code, step, body)


def _read(account: Any, match: Match) -> Any:
    response = signed_in(account).get(f"/api/v1/matches/{match.public_code}")
    assert response.status_code == 200
    return response.json()


def _codes(account: Any, path: str) -> list[str]:
    response = signed_in(account).get(path)
    assert response.status_code == 200
    return [item["code"] for item in response.json()["items"]]


def _in_days(days: int) -> str:
    return (datetime.now(UTC).date() + timedelta(days=days)).isoformat()


# Disputing and withdrawing


def test_a_player_disputes_the_void_and_withdraws(
    voided: Match, players: list[Player]
) -> None:
    client = signed_in(players[0].account)

    response = _post(client, voided.public_code)

    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["viewer_state"]) == ("voided", "voided")
    assert body["void_dispute"] == {
        "open": True,
        "ends_on": _in_days(30),
        "can_dispute_until": None,
        "my_dispute": "open",
        "outcome": None,
    }

    response = _post(client, voided.public_code, "withdraw")

    assert response.status_code == 200
    assert response.json()["void_dispute"] == {
        "open": False,
        "ends_on": None,
        "can_dispute_until": None,
        "my_dispute": "withdrawn",
        "outcome": None,
    }


@pytest.mark.parametrize("step", ["", "withdraw"])
def test_anyone_else_gets_the_unknown_code_answer(
    disputed: Match, member: User, step: str
) -> None:
    for account in (UserFactory.create(), PlayerFactory.create().account, member):
        client = signed_in(account)
        refused = _post(client, disputed.public_code, step)
        unknown = _post(client, UNKNOWN_MATCH, step)
        assert refused.status_code == unknown.status_code == 404
        assert refused.json() == unknown.json()


def test_a_void_that_is_not_the_organizers_own_cannot_be_disputed(
    event: Event, players: list[Player], member: User
) -> None:
    match = event_match(event, players, member)
    client = signed_in(players[0].account)
    confirmed = _post(client, match.public_code)
    void_for_test(match)

    response = _post(client, match.public_code)

    assert confirmed.status_code == response.status_code == 409
    assert response.json()["code"] == "conflict"
    assert _read(players[0].account, match)["void_dispute"] is None


@pytest.mark.parametrize("how", ["app_void", "app_correction", "bulk_void"])
def test_a_voided_direct_match_has_no_void_to_dispute(
    how: str, players: list[Player], member: User, moderator: User
) -> None:
    """A direct match has no Event, so no Organizer voided it (ADR 0128)."""
    app = direct_application(name="Made-up Ladder")
    batch = SubmissionBatch.objects.create(submitted_by_application=app)
    match = event_match(
        None,  # type: ignore[arg-type]
        players,
        None,  # type: ignore[arg-type]
        submitted_by_application=app,
        match_type=MatchType.LEAGUE,
        submission_batch=batch if how == "bulk_void" else None,
    )
    end_direct_trial_for_test(app)
    if how == "app_void":
        void_match(match, actor=app)
    elif how == "app_correction":
        edit_match(
            match,
            actor=app,
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=((11, 1), (11, 2)),
            played_on=WORKFLOW_PLAYED_ON,
        )
    else:
        void_submission_batch(batch, actor=moderator, reason=REASON)
    player = signed_in(players[0].account)

    seen = _read(players[0].account, match)
    refused = _post(player, match.public_code)

    assert seen["status"] == "voided"
    assert seen["sent_by_app"] == {"name": "Made-up Ladder"}
    assert seen["void_dispute"] is None
    assert (refused.status_code, refused.json()["code"]) == (409, "conflict")
    assert _post(signed_in(member), match.public_code).status_code == 404
    assert not VoidDispute.objects.exists()
    assert _codes(players[0].account, MINE) == []


def test_the_window_closes_after_thirty_days(
    event: Event, players: list[Player], member: User
) -> None:
    match = organizer_void(event_match(event, players, member), member, days_ago=31)

    assert _read(players[0].account, match)["void_dispute"] == {
        "open": False,
        "ends_on": None,
        "can_dispute_until": None,
        "my_dispute": "none",
        "outcome": None,
    }
    assert _post(signed_in(players[0].account), match.public_code).status_code == 409


# Settling


@pytest.mark.parametrize("step", SETTLING)
def test_the_settling_operations_hide_the_match_from_everyone_else(
    event: Event, disputed: Match, players: list[Player], moderator: User, step: str
) -> None:
    outsider = UserFactory.create()
    OrganizerMemberFactory.create(organizer=verified_organizer(), account=outsider)
    for account in (
        outsider,
        players[0].account,
        moderator,
        member_of(event, players[3].account),
        member_of(event, mfa=False),
        member_of(event, hold_ends_at=timezone.now() + timedelta(hours=1)),
    ):
        client = signed_in(account)
        # An unknown player code must not be told apart either.
        for lineup in (players, [PlayerFactory.build(public_code="P-X")] * 4):
            refused = _settle(client, disputed.public_code, step, lineup)
            assert refused.status_code == 404
            assert refused.json() == _settle(client, UNKNOWN_MATCH, step, lineup).json()
    assert Match.objects.count() == 1
    assert VoidDispute.objects.get().outcome == ""


@pytest.mark.parametrize("step", SETTLING)
@pytest.mark.parametrize("change", [unverify, back_to_trial])
def test_an_organizer_without_standing_settles_nothing(
    event: Event,
    disputed: Match,
    players: list[Player],
    member: User,
    step: str,
    change: Any,
) -> None:
    change(event.organizer)

    response = _settle(signed_in(member), disputed.public_code, step, players)

    assert response.status_code == 404


def test_upholding_returns_the_voided_match(
    disputed: Match, players: list[Player], member: User
) -> None:
    response = _resolve(signed_in(member), disputed, "upheld")

    assert response.status_code == 200
    body = response.json()
    assert (body["code"], body["status"]) == (disputed.public_code, "voided")
    assert body["void_dispute"]["outcome"] == "upheld"
    seen = _read(players[0].account, disputed)["void_dispute"]
    assert seen == {
        "open": False,
        "ends_on": None,
        "can_dispute_until": None,
        "my_dispute": "closed",
        "outcome": "upheld",
    }
    # Final for a teammate who never disputed it.
    other = _read(players[1].account, disputed)["void_dispute"]
    assert (other["my_dispute"], other["can_dispute_until"]) == ("none", None)
    again = _resolve(signed_in(member), disputed, "restored")
    assert again.status_code == 409


def test_restoring_returns_the_new_match(
    disputed: Match, players: list[Player], member: User
) -> None:
    response = _resolve(signed_in(member), disputed, "restored")

    assert response.status_code == 200
    body = response.json()
    new = Match.objects.get(corrects=disputed)
    assert (body["code"], body["status"]) == (new.public_code, "confirmed")
    assert body["void_dispute"] is None
    old = _read(players[0].account, disputed)
    assert (old["status"], old["void_dispute"]["outcome"]) == ("voided", "restored")


def test_correcting_returns_the_corrected_match(
    disputed: Match, players: list[Player], member: User
) -> None:
    body = _correction(players)

    response = _post(signed_in(member), disputed.public_code, "correction", body)

    assert response.status_code == 200
    assert response.json()["status"] == "confirmed"
    assert response.json()["games"][0] == {"number": 1, "team_a": 11, "team_b": 3}
    old = _read(players[0].account, disputed)
    assert old["void_dispute"]["outcome"] == "corrected"


def test_a_correction_that_names_the_settling_member_is_refused(
    disputed: Match, players: list[Player], member: User
) -> None:
    own = PlayerFactory.create(account=member)

    response = _post(
        signed_in(member),
        disputed.public_code,
        "correction",
        _correction([own, *players[1:]]),
    )

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({}, 409),
        ({"games": [{"team_a": 11, "team_b": 11}]}, 409),
        ({"team_a": ["P-0000-0000", "P-0000-0001"]}, 422),
    ],
)
def test_with_nothing_disputed_both_corrections_answer_alike(
    voided: Match,
    event: Event,
    players: list[Player],
    member: User,
    change: dict[str, Any],
    status: int,
) -> None:
    live = event_match(event, players, member, games=((11, 8), (11, 9)))
    client = signed_in(member)
    body = _correction(players, **change)

    void = _post(client, voided.public_code, "correction", body)
    match = client.post(
        f"/api/v1/matches/{live.public_code}/dispute-correction",
        body,
        content_type="application/json",
    )

    assert void.status_code == match.status_code == status
    assert void.json() == match.json()


def test_a_bad_correction_names_the_body_field(
    disputed: Match, players: list[Player], member: User
) -> None:
    client = signed_in(member)
    code = disputed.public_code

    unfinished = _post(
        client,
        code,
        "correction",
        _correction(players, games=[{"team_a": 11, "team_b": 10}]),
    )
    unknown = _post(
        client, code, "correction", _correction(players, team_a=["P-X", "P-Y"])
    )

    assert unfinished.status_code == unknown.status_code == 422
    assert unfinished.json()["errors"][0]["field"].startswith("body.games")
    assert unknown.json()["errors"][0]["field"] == "body.team_a.0"


@pytest.mark.parametrize("reason", ["", "   ", "x" * 1001])
@pytest.mark.parametrize("step", SETTLING)
def test_settling_needs_a_reason(
    disputed: Match, players: list[Player], member: User, step: str, reason: str
) -> None:
    body: dict[str, Any] = (
        {"outcome": "upheld"} if step == "resolve" else _correction(players)
    )
    response = _post(
        signed_in(member), disputed.public_code, step, {**body, "reason": reason}
    )

    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "body.reason"


@pytest.mark.parametrize("step", SETTLING)
def test_with_no_open_dispute_settling_is_a_conflict(
    voided: Match, players: list[Player], member: User, step: str
) -> None:
    response = _settle(signed_in(member), voided.public_code, step, players)

    assert response.status_code == 409
    assert response.json()["code"] == "conflict"


def test_the_same_result_recorded_again_refuses_the_restore(
    event: Event, disputed: Match, players: list[Player], member: User
) -> None:
    again = event_match(event, players, member)

    response = _resolve(signed_in(member), disputed, "restored")

    assert response.status_code == 409
    [error] = response.json()["errors"]
    assert (error["code"], error["existing_code"]) == (
        "duplicate_match",
        again.public_code,
    )
    assert _read(players[0].account, disputed)["void_dispute"]["open"] is True


# What the response says


def test_a_player_who_can_dispute_is_told_until_when(
    voided: Match, players: list[Player]
) -> None:
    assert _read(players[2].account, voided)["void_dispute"] == {
        "open": False,
        "ends_on": None,
        "can_dispute_until": _in_days(30),
        "my_dispute": "none",
        "outcome": None,
    }


def test_the_end_counts_from_the_oldest_open_dispute(
    disputed: Match, players: list[Player]
) -> None:
    age_disputes(disputed, timezone.now() - timedelta(days=10))
    dispute_void(disputed, actor=players[1].account)

    assert _read(players[2].account, disputed)["void_dispute"]["ends_on"] == (
        _in_days(20)
    )


def test_an_expired_dispute_shows_its_outcome(
    disputed: Match, players: list[Player]
) -> None:
    age_disputes(disputed, timezone.now() - timedelta(days=31))
    expire_disputes_and_holds()

    seen = _read(players[0].account, disputed)["void_dispute"]

    assert (seen["open"], seen["outcome"]) == (False, "expired")


def test_only_players_and_settling_members_see_the_dispute(
    event: Event, disputed: Match, players: list[Player], member: User
) -> None:
    """The Event list shows the match to every member with event authority."""
    path = f"/api/v1/organizer/events/{event.public_code}/matches"

    def seen(account: Any) -> Any:
        [item] = signed_in(account).get(path).json()["items"]
        return item["void_dispute"]

    assert seen(member)["open"] is True
    assert seen(member)["my_dispute"] == "none"
    assert seen(member)["can_dispute_until"] is None
    back_to_trial(event.organizer)
    assert seen(member) is None
    playing = member_of(event, players[1].account)
    assert seen(playing)["open"] is True


def test_no_response_says_who_disputed(
    disputed: Match, players: list[Player], member: User
) -> None:
    body = _read(players[1].account, disputed)["void_dispute"]
    [item] = signed_in(member).get(ORGANIZER).json()["items"]

    for shown in (body, item["void_dispute"]):
        assert set(shown) == {
            "open",
            "ends_on",
            "can_dispute_until",
            "my_dispute",
            "outcome",
        }
        assert players[0].public_code not in json.dumps(shown, cls=DjangoJSONEncoder)


# Lists


def test_the_lists_hold_open_void_disputes_only(
    event: Event, disputed: Match, players: list[Player], member: User
) -> None:
    other = member_of(event)
    undisputed = organizer_void(
        event_match(event, players, member, games=((11, 1), (11, 2))), member
    )
    code = disputed.public_code

    assert _codes(players[0].account, MINE) == [code]
    # A player who did not dispute it sees the open case too.
    assert _codes(players[3].account, MINE) == [code]
    assert _codes(member, ORGANIZER) == _codes(other, ORGANIZER) == [code]
    assert undisputed.status == MatchStatus.VOIDED

    _resolve(signed_in(member), disputed, "upheld")

    assert _codes(players[0].account, MINE) == []
    assert _codes(member, ORGANIZER) == []


@pytest.mark.parametrize("step", ["withdraw", "upheld", "restored", "correction"])
def test_an_event_match_an_app_sent_shows_no_app_while_its_void_is_disputed(
    step: str, event: Event, players: list[Player], member: User
) -> None:
    """``sent_by_app`` is for direct matches only (#561)."""
    match = event_match(
        event,
        players,
        None,  # type: ignore[arg-type]
        submitted_by_application=approved_application(organizer=event.organizer),
    )
    organizer_void(match, member)
    player, settler = signed_in(players[0].account), signed_in(member)

    opened = _post(player, match.public_code)
    [mine] = player.get(MINE).json()["items"]
    [organizers] = settler.get(ORGANIZER).json()["items"]
    if step == "withdraw":
        ended = _post(player, match.public_code, "withdraw")
    elif step == "correction":
        ended = _post(settler, match.public_code, step, _correction(players))
    else:
        ended = _resolve(settler, match, step)

    assert (opened.status_code, ended.status_code) == (200, 200)
    for shown in (opened.json(), mine, organizers, ended.json()):
        assert shown["event"]["code"] == event.public_code
        assert shown["sent_by_app"] is None


def test_the_organizer_list_leaves_out_what_the_member_cannot_settle(
    event: Event, disputed: Match, players: list[Player], member: User
) -> None:
    for account in (
        UserFactory.create(),
        member_of(event, players[1].account),
        member_of(event, mfa=False),
        member_of(event, hold_ends_at=timezone.now() + timedelta(hours=1)),
    ):
        assert _codes(account, ORGANIZER) == []
    back_to_trial(event.organizer)
    assert _codes(member, ORGANIZER) == []


def test_the_lists_leave_out_other_players_and_organizers(
    disputed: Match, players: list[Player], member: User
) -> None:
    elsewhere: Event = EventFactory.create(organizer=verified_organizer())
    outsiders = [PlayerFactory.create().account, member_of(elsewhere)]

    for account in outsiders:
        assert _codes(account, MINE) == []
        assert _codes(account, ORGANIZER) == []

    assert _codes(players[0].account, MINE) == [disputed.public_code]
    assert _codes(member, ORGANIZER) == [disputed.public_code]


def test_the_other_lists_do_not_change(
    disputed: Match, players: list[Player], member: User
) -> None:
    assert _codes(players[0].account, "/api/v1/me/matches/disputes") == []
    assert _codes(member, "/api/v1/me/matches/organizer-disputes") == []


def test_the_lists_use_the_same_queries_for_one_match_and_four(
    event: Event, disputed: Match, players: list[Player], member: User
) -> None:
    paths = [
        (players[0].account, MINE),
        (players[0].account, "/api/v1/me/matches"),
        (member, ORGANIZER),
        (member, f"/api/v1/organizer/events/{event.public_code}/matches"),
    ]

    def counts() -> list[int]:
        found = []
        for account, path in paths:
            client = signed_in(account)
            client.get(path)
            with CaptureQueriesContext(connection) as queries:
                assert client.get(path).status_code == 200
            found.append(len(queries))
        return found

    one = counts()
    for score in (1, 2, 3):
        match = event_match(event, players, member, games=((11, score), (11, 4)))
        dispute_void(organizer_void(match, member), actor=players[0].account)

    assert len(_codes(players[0].account, MINE)) == 4
    assert counts() == one


# The document


def test_the_operations_and_their_conflicts_are_documented() -> None:
    paths = api.get_openapi_schema()["paths"]
    base = "/api/v1/matches/{code}/void-dispute"

    assert {
        path: next(iter(paths[path].values()))["operationId"]
        for path in paths
        if "void-dispute" in path
    } == {
        base: "dispute_match_void",
        f"{base}/withdraw": "withdraw_void_dispute",
        f"{base}/resolve": "resolve_void_dispute",
        f"{base}/correction": "correct_disputed_void",
        MINE: "list_my_void_disputes",
        ORGANIZER: "list_organizer_void_disputes",
    }
