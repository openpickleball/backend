"""The Organizer's match operations for its Event (#566).

A member of the Event's verified Organizer lists every match of the
Event, adds one, corrects one, and voids one. The changes need the
Organizer out of its trial, the match not a trial match, and today within
30 days of the Event's end. A member may change a match they play in,
except one with a dispute, open or settled (#596). Anyone else gets the same 404 as an unknown
code. Made-up data only.
"""

from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from allauth.account.internal.flows.login import record_authentication
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core import mail
from django.test import Client
from django.utils import timezone

from apps.accounts.mfa import has_mfa
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import MemberRole, Organizer
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import (
    OrganizerMemberFactory,
    end_trial_for_test,
    verified_organizer,
    verify,
)
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    MatchType,
    NoticeDigestEntry,
)
from apps.matches.results_files import process_results_file
from apps.matches.services import record_match
from apps.matches.tests.clock import pin_today
from apps.matches.tests.factories import direct_application, raw_update, void_for_test
from apps.matches.tests.results_file_builders import row, upload
from apps.matches.workflow import dispute_match
from apps.notifications.models import Notification, NotificationKind
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

PLAYED_ON = date(2026, 6, 1)
GAMES = ((11, 7), (11, 9))
REASON = "Made-up reason for a test."
UNKNOWN_EVENT = "E-0000-0000-0000"


def signed_in(account: Any) -> Client:
    """A client signed in as ``account`` with a recent sign-in step, as a
    real login leaves: ``force_login`` records the MFA step for an
    Account with MFA, and this records the password step for one
    without, so the step-up (#566) passes and the refusal under test is
    the one answered."""
    client = Client()
    client.force_login(account)
    if not has_mfa(account):
        session = client.session
        record_authentication(
            SimpleNamespace(session=session), account, "password", email=account.email
        )
        session.save()
    return client


def _member(
    event: Event,
    account: User | None = None,
    *,
    role: str = MemberRole.ADMIN,
    **kwargs: Any,
) -> User:
    member: User = account or UserFactory.create()
    OrganizerMemberFactory.create(
        organizer=event.organizer, account=member, role=role, **kwargs
    )
    return member


def _record(event: Event, players: list[Player], played_on: date = PLAYED_ON) -> Match:
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=GAMES,
        played_on=played_on,
        submitted_by_user=_member(event),
        event=event,
    ).match


def _status(match: Match) -> str:
    return Match.objects.get(pk=match.pk).status


def _body(players: list[Player], **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "format": "doubles",
        "team_a": [p.public_code for p in players[:2]],
        "team_b": [p.public_code for p in players[2:]],
        "games": [{"team_a": 11, "team_b": 3}, {"team_a": 11, "team_b": 5}],
        "played_on": PLAYED_ON.isoformat(),
    }
    body.update(overrides)
    return body


def _list(client: Client, event: Event | str) -> Any:
    code = event if isinstance(event, str) else event.public_code
    return client.get(f"/api/v1/organizer/events/{code}/matches")


def _add(client: Client, event: Event, body: dict[str, Any]) -> Any:
    return client.post(
        f"/api/v1/organizer/events/{event.public_code}/matches",
        body,
        content_type="application/json",
    )


def _correct(client: Client, match: Match, body: dict[str, Any]) -> Any:
    return client.post(
        f"/api/v1/organizer/matches/{match.public_code}/correction",
        body,
        content_type="application/json",
    )


def _void(client: Client, match: Match, reason: Any = REASON) -> Any:
    body = {} if reason is None else {"reason": reason}
    return client.post(
        f"/api/v1/organizer/matches/{match.public_code}/void",
        body,
        content_type="application/json",
    )


def _unverify(event: Event) -> None:
    verifier = event.organizer.verified_by
    assert verifier is not None
    unverify_organizer(event.organizer, actor=verifier)


def _windowed(monkeypatch: pytest.MonkeyPatch, days_after_end: int) -> Event:
    """An Event that ended ``days_after_end`` days before a pinned today
    (UTC), the day the change window then reads."""
    end = pin_today(monkeypatch) - timedelta(days=days_after_end)
    made: Event = EventFactory.create(
        organizer=verified_organizer(),
        start_date=end - timedelta(days=2),
        end_date=end,
    )
    return made


# List.


@pytest.mark.parametrize("role", [MemberRole.ADMIN, MemberRole.MATCH_MANAGER])
def test_a_member_lists_every_match_of_the_event_newest_first(
    event: Event, players: list[Player], role: str
) -> None:
    older = _record(event, players, PLAYED_ON - timedelta(days=1))
    voided = void_for_test(_record(event, players))
    other_event: Event = EventFactory.create(organizer=event.organizer)
    _record(other_event, [PlayerFactory.create() for _ in range(4)])

    response = _list(signed_in(_member(event, role=role)), event)

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 2
    assert [item["code"] for item in body["items"]] == [
        voided.public_code,
        older.public_code,
    ]
    assert body["items"][0]["status"] == MatchStatus.VOIDED
    assert body["items"][0]["results_file"] is None


def test_the_list_names_a_match_s_results_file(event: Event) -> None:
    member = _member(event)
    me, other = PlayerFactory.create(), PlayerFactory.create()
    results_file = upload(member, event, [row(me, other, 5)])
    process_results_file(results_file.pk)

    response = _list(signed_in(member), event)

    [item] = response.json()["items"]
    assert item["results_file"] == results_file.public_code


def test_a_member_in_trial_may_list(players: list[Player]) -> None:
    trial_event: Event = EventFactory.create(organizer=verified_organizer(trial=True))
    _record(trial_event, players)

    response = _list(signed_in(_member(trial_event)), trial_event)

    assert response.status_code == 200
    assert response.json()["count"] == 1


# The list's queries for any number of matches, with or without Results
# Files: the session and the Account, the Event and the member check, the
# page's count and matches, and the prefetches.
LIST_QUERIES = 14


@pytest.mark.parametrize(("singles", "uploaded"), [(1, 0), (0, 1), (4, 3)])
def test_the_list_takes_a_fixed_number_of_queries(
    event: Event, django_assert_num_queries: Any, singles: int, uploaded: int
) -> None:
    member = _member(event)
    client = signed_in(member)
    for _ in range(singles):
        _record(event, [PlayerFactory.create() for _ in range(4)])
    if uploaded:
        rows = [
            row(PlayerFactory.create(), PlayerFactory.create(), 5)
            for _ in range(uploaded)
        ]
        process_results_file(upload(member, event, rows).pk)

    with django_assert_num_queries(LIST_QUERIES):
        response = _list(client, event)

    body = response.json()
    assert body["count"] == singles + uploaded
    assert sum(item["results_file"] is not None for item in body["items"]) == uploaded


def _moderator() -> User:
    account: User = UserFactory.create(mfa=True)
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="matches", codename="moderate_match"
        )
    )
    return account


def _refused_list_actors(event: Event) -> list[User]:
    other: Event = EventFactory.create(organizer=verified_organizer())
    return [
        UserFactory.create(),
        _member(event, mfa=False),
        _member(event, hold_ends_at=timezone.now() + timedelta(hours=1)),
        _member(other),
        _moderator(),
    ]


def test_anyone_else_gets_404_on_the_list(event: Event, players: list[Player]) -> None:
    _record(event, players)
    for account in _refused_list_actors(event):
        assert _list(signed_in(account), event).status_code == 404
    assert _list(signed_in(_member(event)), UNKNOWN_EVENT).status_code == 404


def test_an_unverified_organizer_s_member_gets_404(
    event: Event, players: list[Player]
) -> None:
    member = _member(event)
    _record(event, players)
    _unverify(event)

    assert _list(signed_in(member), event).status_code == 404


# Add.


@pytest.mark.parametrize("role", [MemberRole.ADMIN, MemberRole.MATCH_MANAGER])
def test_a_member_adds_a_confirmed_match(
    event: Event, players: list[Player], role: str
) -> None:
    member = _member(event, role=role)

    response = _add(signed_in(member), event, _body(players))

    assert response.status_code == 201, response.json()
    match = Match.objects.get(public_code=response.json()["code"])
    assert match.status == MatchStatus.CONFIRMED
    assert match.event_id == event.pk
    assert match.submitted_by_user_id == member.pk


def test_the_same_match_again_is_a_duplicate(
    event: Event, players: list[Player]
) -> None:
    client = signed_in(_member(event))
    assert _add(client, event, _body(players)).status_code == 201

    response = _add(client, event, _body(players))

    assert response.status_code == 409
    assert response.json()["code"] == "duplicate_match"


def test_adding_the_exact_pending_match_confirms_it_with_200(
    event: Event, players: list[Player]
) -> None:
    pending = _record(event, players)
    raw_update(pending, status=MatchStatus.PENDING)
    body = _body(
        players,
        games=[{"team_a": 11, "team_b": 7}, {"team_a": 11, "team_b": 9}],
    )

    response = _add(signed_in(_member(event)), event, body)

    assert response.status_code == 200, response.json()
    assert response.json()["code"] == pending.public_code
    assert _status(pending) == MatchStatus.CONFIRMED


def test_a_member_who_plays_repeats_a_pending_match_with_200(
    event: Event, players: list[Player]
) -> None:
    pending = _record(event, players)
    raw_update(pending, status=MatchStatus.PENDING)
    body = _body(
        players,
        games=[{"team_a": 11, "team_b": 7}, {"team_a": 11, "team_b": 9}],
    )
    member = _member(event, players[0].account)
    client = signed_in(member)

    first = _add(client, event, body)
    again = _add(client, event, body)

    assert first.status_code == again.status_code == 200, first.json()
    assert first.json()["code"] == again.json()["code"] == pending.public_code
    assert _status(pending) == MatchStatus.CONFIRMED
    confirm = (AuditAction.MATCH_CONFIRM, "", True)
    assert _audit_of(pending, member).count(confirm) == 1


def test_a_member_who_plays_adds_a_confirmed_match(
    event: Event, players: list[Player]
) -> None:
    member = _member(event, players[3].account)

    response = _add(signed_in(member), event, _body(players))

    assert response.status_code == 201, response.json()
    match = Match.objects.get(public_code=response.json()["code"])
    assert match.status == MatchStatus.CONFIRMED
    assert match.submitted_by_user_id == member.pk


def test_a_bad_body_is_422_under_body(event: Event, players: list[Player]) -> None:
    response = _add(
        signed_in(_member(event)),
        event,
        _body(players, games=[{"team_a": 11, "team_b": 10}]),
    )

    assert response.status_code == 422
    assert all(
        error["field"].startswith("body.") for error in response.json()["errors"]
    )


def test_an_organizer_in_trial_may_not_add(players: list[Player]) -> None:
    trial_event: Event = EventFactory.create(organizer=verified_organizer(trial=True))

    response = _add(signed_in(_member(trial_event)), trial_event, _body(players))

    assert response.status_code == 409
    assert response.json()["code"] == "organizer_trial"
    assert not Match.objects.exists()


@pytest.mark.parametrize(("days", "allowed"), [(30, True), (31, False)])
def test_adding_closes_30_days_after_the_event(
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
    days: int,
    allowed: bool,
) -> None:
    event = _windowed(monkeypatch, days)

    response = _add(
        signed_in(_member(event)),
        event,
        _body(players, played_on=event.end_date.isoformat()),
    )

    if allowed:
        assert response.status_code == 201, response.json()
    else:
        assert response.status_code == 409
        assert response.json()["code"] == "change_window_closed"
        assert not Match.objects.exists()


def test_anyone_else_gets_404_on_add(event: Event, players: list[Player]) -> None:
    for account in _refused_list_actors(event):
        assert _add(signed_in(account), event, _body(players)).status_code == 404
    assert not Match.objects.exists()


# Correct.


@pytest.mark.parametrize("role", [MemberRole.ADMIN, MemberRole.MATCH_MANAGER])
def test_a_member_corrects_a_confirmed_match(
    event: Event, players: list[Player], role: str
) -> None:
    match = _record(event, players)
    member = _member(event, role=role)

    response = _correct(signed_in(member), match, _body(players, reason=REASON))

    assert response.status_code == 200, response.json()
    corrected = Match.objects.get(public_code=response.json()["code"])
    assert corrected.corrects_id == match.pk
    assert corrected.status == MatchStatus.CONFIRMED
    assert corrected.game_target == match.game_target
    assert _status(match) == MatchStatus.VOIDED
    [edit] = AuditEvent.objects.filter(
        action=AuditAction.MATCH_EDIT,
        target_content_type=ContentType.objects.get_for_model(Match),
        target_object_id=str(match.pk),
    )
    assert edit.reason == REASON
    assert edit.actor_user_id == member.pk


def test_a_member_corrects_a_disputed_match(
    event: Event, players: list[Player]
) -> None:
    match = dispute_match(_record(event, players), actor=players[0].account)

    response = _correct(signed_in(_member(event)), match, _body(players, reason=REASON))

    assert response.status_code == 200, response.json()
    assert response.json()["status"] == MatchStatus.CONFIRMED


def test_a_correction_needs_a_reason(event: Event, players: list[Player]) -> None:
    match = _record(event, players)
    client = signed_in(_member(event))

    assert _correct(client, match, _body(players)).status_code == 422
    assert _correct(client, match, _body(players, reason="  ")).status_code == 422
    assert _status(match) == MatchStatus.CONFIRMED


def test_a_voided_match_gets_409_conflict(event: Event, players: list[Player]) -> None:
    match = void_for_test(_record(event, players))
    client = signed_in(_member(event))

    corrected = _correct(client, match, _body(players, reason=REASON))
    voided = _void(client, match)

    for response in (corrected, voided):
        assert response.status_code == 409
        assert response.json()["code"] == "conflict"


def test_a_member_who_plays_corrects_a_match(
    event: Event, players: list[Player]
) -> None:
    match = _record(event, players)

    response = _correct(
        signed_in(_member(event, players[0].account)),
        match,
        _body(players, reason=REASON),
    )

    assert response.status_code == 200, response.json()
    assert response.json()["status"] == MatchStatus.CONFIRMED
    assert _status(match) == MatchStatus.VOIDED


def test_a_member_may_join_the_new_teams(event: Event, players: list[Player]) -> None:
    match = _record(event, players)
    newcomer = PlayerFactory.create()
    body = _body(players, reason=REASON)
    body["team_b"] = [players[2].public_code, newcomer.public_code]

    response = _correct(signed_in(_member(event, newcomer.account)), match, body)

    assert response.status_code == 200, response.json()
    assert _status(match) == MatchStatus.VOIDED


def test_a_trial_match_gets_409_after_the_trial(players: list[Player]) -> None:
    organizer = verified_organizer(trial=True)
    trial_event: Event = EventFactory.create(organizer=organizer)
    match = _record(trial_event, players)
    end_trial_for_test(organizer)
    client = signed_in(_member(trial_event))

    corrected = _correct(client, match, _body(players, reason=REASON))
    voided = _void(client, match)

    for response in (corrected, voided):
        assert response.status_code == 409
        assert response.json()["code"] == "organizer_trial"
    assert _status(match) == MatchStatus.PENDING


@pytest.mark.parametrize(("days", "allowed"), [(30, True), (31, False)])
def test_changes_close_30_days_after_the_event(
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
    days: int,
    allowed: bool,
) -> None:
    event = _windowed(monkeypatch, days)
    first = _record(event, players, event.end_date)
    second = _record(event, [PlayerFactory.create() for _ in range(4)], event.end_date)
    client = signed_in(_member(event))

    corrected = _correct(
        client,
        first,
        _body(players, reason=REASON, played_on=event.end_date.isoformat()),
    )
    voided = _void(client, second)

    for response in (corrected, voided):
        if allowed:
            assert response.status_code == 200, response.json()
        else:
            assert response.status_code == 409
            assert response.json()["code"] == "change_window_closed"
    expected = MatchStatus.VOIDED if allowed else MatchStatus.CONFIRMED
    assert _status(first) == expected
    assert _status(second) == expected


def _refused_change_actors(event: Event) -> list[User]:
    return _refused_list_actors(event)


def test_anyone_else_gets_404_on_correct_and_void(
    event: Event, players: list[Player]
) -> None:
    match = _record(event, players)
    actors = _refused_change_actors(event)
    written = AuditEvent.objects.count()
    for account in actors:
        client = signed_in(account)
        assert _correct(client, match, _body(players, reason=REASON)).status_code == (
            404
        )
        assert _void(client, match).status_code == 404
    assert _status(match) == MatchStatus.CONFIRMED
    assert AuditEvent.objects.count() == written


def test_an_unverified_organizer_s_member_may_not_change(
    event: Event, players: list[Player]
) -> None:
    match = _record(event, players)
    client = signed_in(_member(event))
    _unverify(event)

    assert _correct(client, match, _body(players, reason=REASON)).status_code == 404
    assert _void(client, match).status_code == 404
    assert _status(match) == MatchStatus.CONFIRMED


def test_a_match_with_no_event_gets_404(event: Event, pending: Match) -> None:
    client = signed_in(_member(event))

    assert _void(client, pending).status_code == 404


def test_an_unknown_match_gets_404(event: Event) -> None:
    response = signed_in(_member(event)).post(
        "/api/v1/organizer/matches/M-0000-0000-0000/void",
        {"reason": REASON},
        content_type="application/json",
    )

    assert response.status_code == 404


# Void.


@pytest.mark.parametrize("role", [MemberRole.ADMIN, MemberRole.MATCH_MANAGER])
def test_a_member_voids_a_match(event: Event, players: list[Player], role: str) -> None:
    match = _record(event, players)
    member = _member(event, role=role)

    response = _void(signed_in(member), match)

    assert response.status_code == 200, response.json()
    assert response.json()["status"] == MatchStatus.VOIDED
    [voided] = AuditEvent.objects.filter(
        action=AuditAction.MATCH_VOID,
        target_content_type=ContentType.objects.get_for_model(Match),
        target_object_id=str(match.pk),
    )
    assert voided.reason == REASON
    assert voided.actor_user_id == member.pk


def test_a_member_voids_a_disputed_match(event: Event, players: list[Player]) -> None:
    match = dispute_match(_record(event, players), actor=players[0].account)

    response = _void(signed_in(_member(event)), match)

    assert response.status_code == 200, response.json()
    assert (
        AuditEvent.objects.filter(
            action=AuditAction.DISPUTE_OUTCOME,
            target_content_type=ContentType.objects.get_for_model(Match),
            target_object_id=str(match.pk),
        ).count()
        == 1
    )


def test_a_void_needs_a_reason(event: Event, players: list[Player]) -> None:
    match = _record(event, players)
    client = signed_in(_member(event))

    assert _void(client, match, reason=None).status_code == 422
    assert _void(client, match, reason=" ").status_code == 422
    assert _void(client, match, reason="x" * 1001).status_code == 422
    assert _status(match) == MatchStatus.CONFIRMED


def test_a_member_who_plays_voids_a_match(event: Event, players: list[Player]) -> None:
    match = _record(event, players)

    response = _void(signed_in(_member(event, players[2].account)), match)

    assert response.status_code == 200, response.json()
    assert _status(match) == MatchStatus.VOIDED


def _unknown_404(client: Client, path: str, body: dict[str, Any]) -> Any:
    return client.post(
        path.replace("{code}", "M-0000-0000-0000"),
        body,
        content_type="application/json",
    )


def _notice_counts() -> tuple[int, int]:
    return Notification.objects.count(), NoticeDigestEntry.objects.count()


@pytest.mark.digest_waits
def test_a_member_who_plays_gets_404_on_a_disputed_match(
    event: Event,
    players: list[Player],
    django_capture_on_commit_callbacks: Any,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        match = dispute_match(_record(event, players), actor=players[2].account)
    client = signed_in(_member(event, players[0].account))
    written = AuditEvent.objects.count()
    noticed = _notice_counts()
    assert min(noticed) > 0
    correct_body = _body(players, reason=REASON)

    with django_capture_on_commit_callbacks(execute=True):
        corrected = _correct(client, match, correct_body)
        voided = _void(client, match)

    unknown_correct = _unknown_404(
        client, "/api/v1/organizer/matches/{code}/correction", correct_body
    )
    unknown_void = _unknown_404(
        client, "/api/v1/organizer/matches/{code}/void", {"reason": REASON}
    )
    assert corrected.status_code == voided.status_code == 404
    assert corrected.content == unknown_correct.content
    assert voided.content == unknown_void.content
    assert _status(match) == MatchStatus.DISPUTED
    assert AuditEvent.objects.count() == written
    assert _notice_counts() == noticed


@pytest.mark.digest_waits
def test_a_disputed_correction_that_adds_the_member_gets_404(
    event: Event,
    players: list[Player],
    django_capture_on_commit_callbacks: Any,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        match = dispute_match(_record(event, players), actor=players[2].account)
    newcomer = PlayerFactory.create()
    body = _body(players, reason=REASON)
    body["team_b"] = [players[2].public_code, newcomer.public_code]
    client = signed_in(_member(event, newcomer.account))
    noticed = _notice_counts()
    assert min(noticed) > 0

    with django_capture_on_commit_callbacks(execute=True):
        response = _correct(client, match, body)

    assert response.status_code == 404
    assert (
        response.content
        == (
            _unknown_404(client, "/api/v1/organizer/matches/{code}/correction", body)
        ).content
    )
    assert _status(match) == MatchStatus.DISPUTED
    assert _notice_counts() == noticed


def _assert_unknown_404s(client: Client, match: Match, body: dict[str, Any]) -> None:
    path = "/api/v1/organizer/matches/{code}"
    corrected, voided = _correct(client, match, body), _void(client, match)
    assert corrected.status_code == voided.status_code == 404
    assert corrected.content == _unknown_404(client, f"{path}/correction", body).content
    assert (
        voided.content
        == _unknown_404(client, f"{path}/void", {"reason": REASON}).content
    )


def test_a_playing_member_s_disputed_match_is_404_in_the_trial_too(
    players: list[Player],
) -> None:
    trial_event: Event = EventFactory.create(organizer=verified_organizer(trial=True))
    match = dispute_match(_record(trial_event, players), actor=players[2].account)
    client = signed_in(_member(trial_event, players[0].account))

    _assert_unknown_404s(client, match, _body(players, reason=REASON))

    assert _status(match) == MatchStatus.DISPUTED


@pytest.mark.parametrize("plays", [True, False])
def test_a_direct_match_gets_404(
    event: Event, players: list[Player], plays: bool
) -> None:
    direct = record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=GAMES,
        played_on=PLAYED_ON,
        submitted_by_application=direct_application(),
        match_type=MatchType.TOURNAMENT,
    ).match
    status = _status(direct)
    client = signed_in(_member(event, players[0].account if plays else None))

    _assert_unknown_404s(client, direct, _body(players, reason=REASON))

    assert _status(direct) == status


def test_a_playing_member_gets_the_window_and_trial_409s(
    players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    closed = _windowed(monkeypatch, 31)
    old = _record(closed, players, closed.end_date)
    client = signed_in(_member(closed, players[0].account))
    on_end = closed.end_date.isoformat()
    add_body = _body(
        players,
        played_on=on_end,
        games=[{"team_a": 11, "team_b": 1}, {"team_a": 11, "team_b": 2}],
    )

    responses = [
        _add(client, closed, add_body),
        _correct(client, old, _body(players, reason=REASON, played_on=on_end)),
        _void(client, old),
    ]

    for response in responses:
        assert response.status_code == 409
        assert response.json()["code"] == "change_window_closed"
    assert _status(old) == MatchStatus.CONFIRMED

    trial_event: Event = EventFactory.create(organizer=verified_organizer(trial=True))
    trial_match = _record(trial_event, players)
    trial_client = signed_in(_member(trial_event, players[1].account))

    responses = [
        _add(
            trial_client,
            trial_event,
            _body(
                players,
                played_on=PLAYED_ON.isoformat(),
                games=[{"team_a": 11, "team_b": 1}, {"team_a": 11, "team_b": 2}],
            ),
        ),
        _correct(trial_client, trial_match, _body(players, reason=REASON)),
        _void(trial_client, trial_match),
    ]

    for response in responses:
        assert response.status_code == 409
        assert response.json()["code"] == "organizer_trial"
    assert _status(trial_match) == MatchStatus.PENDING


def _audit_of(match: Match, actor: User) -> list[tuple[str, str, bool]]:
    return [
        (event.action, event.reason, event.actor_user_id == actor.pk)
        for event in AuditEvent.objects.filter(
            target_content_type=ContentType.objects.get_for_model(Match),
            target_object_id=str(match.pk),
        ).order_by("pk")
    ]


def _notices(players: list[Player]) -> list[list[str]]:
    return [
        sorted(
            Notification.objects.filter(account=player.account).values_list(
                "kind", flat=True
            )
        )
        for player in players
    ]


def _flags_of(match: Match) -> list[tuple[str, str]]:
    return sorted(MatchFlag.objects.filter(match=match).values_list("reason", "rule"))


def _change_story(
    event: Event, actor: User, sets: dict[str, list[Player]], capture: Any
) -> dict[str, Any]:
    """Add, correct, and void as ``actor``, and what each left behind."""
    recorder = _member(event)
    to_correct = record_match(
        format=MatchFormat.DOUBLES,
        team_a=sets["correct"][:2],
        team_b=sets["correct"][2:],
        games=GAMES,
        played_on=PLAYED_ON,
        submitted_by_user=recorder,
        event=event,
    ).match
    to_void = record_match(
        format=MatchFormat.DOUBLES,
        team_a=sets["void"][:2],
        team_b=sets["void"][2:],
        games=((11, 6), (11, 8)),
        played_on=PLAYED_ON,
        submitted_by_user=recorder,
        event=event,
    ).match
    client = signed_in(actor)
    story: dict[str, Any] = {}
    for op in ("add", "correct", "void"):
        Notification.objects.all().delete()
        with capture(execute=True):
            if op == "add":
                response = _add(client, event, _body(sets[op]))
            elif op == "correct":
                response = _correct(client, to_correct, _body(sets[op], reason=REASON))
            else:
                response = _void(client, to_void)
        if response.status_code not in (200, 201):
            story[op] = {"status_code": response.status_code}
            continue
        stored = Match.objects.get(public_code=response.json()["code"])
        story[op] = {
            "status_code": response.status_code,
            "status": stored.status,
            "audit": _audit_of(stored, actor),
            "flags": _flags_of(stored),
            "notices": _notices(sets[op]),
        }
    story["correct"]["old"] = (_status(to_correct), _audit_of(to_correct, actor))
    return story


@pytest.mark.parametrize("plays", [False, True])
def test_a_playing_member_s_add_correct_and_void_behave_like_another_member_s(
    plays: bool, django_capture_on_commit_callbacks: Any
) -> None:
    event: Event = EventFactory.create(organizer=verified_organizer())
    shared = PlayerFactory.create()
    actor = _member(event, shared.account if plays else None)
    sets = {
        op: [shared, *(PlayerFactory.create() for _ in range(3))]
        for op in ("add", "correct", "void")
    }

    story = _change_story(event, actor, sets, django_capture_on_commit_callbacks)

    recorded = [[NotificationKind.MATCH_RECORDED]] * 4
    voided = [[NotificationKind.MATCH_VOIDED]] * 4
    assert story == {
        "add": {
            "status_code": 201,
            "status": MatchStatus.CONFIRMED,
            "audit": [(AuditAction.MATCH_CONFIRM, "", True)],
            "flags": [("unusual_submission", "first_matches")],
            "notices": recorded,
        },
        "correct": {
            "status_code": 200,
            "status": MatchStatus.CONFIRMED,
            "audit": [],
            "flags": [],
            "notices": recorded,
            "old": (
                MatchStatus.VOIDED,
                [
                    (AuditAction.MATCH_CONFIRM, "", False),
                    (AuditAction.MATCH_EDIT, REASON, True),
                ],
            ),
        },
        "void": {
            "status_code": 200,
            "status": MatchStatus.VOIDED,
            "audit": [
                (AuditAction.MATCH_CONFIRM, "", False),
                (AuditAction.MATCH_VOID, REASON, True),
            ],
            "flags": [("unusual_submission", "first_matches")],
            "notices": voided,
        },
    }


def test_a_correction_s_players_get_the_recorded_notice(
    event: Event,
    players: list[Player],
    django_capture_on_commit_callbacks: Any,
) -> None:
    match = _record(event, players)
    client = signed_in(_member(event))
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        response = _correct(client, match, _body(players, reason=REASON))

    assert response.status_code == 200, response.json()
    recorded = [
        message.to[0]
        for message in mail.outbox
        if message.subject == "A match you played in was recorded on OPEN"
    ]
    assert sorted(recorded) == sorted(p.account.email for p in players)


def _subjects_to(subject: str) -> list[str]:
    return sorted(m.to[0] for m in mail.outbox if m.subject == subject)


def test_an_added_match_s_players_get_the_recorded_notice(
    event: Event,
    players: list[Player],
    django_capture_on_commit_callbacks: Any,
) -> None:
    client = signed_in(_member(event))

    with django_capture_on_commit_callbacks(execute=True):
        response = _add(client, event, _body(players))

    assert response.status_code == 201, response.json()
    assert _subjects_to("A match you played in was recorded on OPEN") == sorted(
        p.account.email for p in players
    )


def test_a_void_tells_each_active_player(
    event: Event,
    players: list[Player],
    django_capture_on_commit_callbacks: Any,
) -> None:
    match = _record(event, players)
    gone = players[1].account
    gone.is_active = False
    gone.save(update_fields=["is_active"])
    client = signed_in(_member(event))
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        response = _void(client, match)

    assert response.status_code == 200, response.json()
    active = sorted(p.account.email for p in players if p.account.pk != gone.pk)
    assert _subjects_to("A match you played in was voided on OPEN") == active
    assert (
        sorted(
            Notification.objects.filter(kind=NotificationKind.MATCH_VOIDED).values_list(
                "account__email", flat=True
            )
        )
        == active
    )


def test_correct_and_void_get_409_while_the_organizer_is_in_its_trial(
    players: list[Player],
) -> None:
    trial_event: Event = EventFactory.create(organizer=verified_organizer(trial=True))
    match = _record(trial_event, players)
    client = signed_in(_member(trial_event))

    corrected = _correct(client, match, _body(players, reason=REASON))
    voided = _void(client, match)

    for response in (corrected, voided):
        assert response.status_code == 409
        assert response.json()["code"] == "organizer_trial"
    assert _status(match) == MatchStatus.PENDING


def test_a_stored_match_gets_409_when_its_organizer_re_enters_a_trial(
    event: Event, players: list[Player]
) -> None:
    match = _record(event, players)
    assert not match.organizer_trial
    client = signed_in(_member(event))
    _unverify(event)
    verify(Organizer.objects.get(pk=event.organizer_id), trial=True)

    corrected = _correct(client, match, _body(players, reason=REASON))
    voided = _void(client, match)

    for response in (corrected, voided):
        assert response.status_code == 409
        assert response.json()["code"] == "organizer_trial"
    assert _status(match) == MatchStatus.CONFIRMED
