"""Direct matches through the partner API (#555, ADR 0128).

An app with direct authority submits a match with no Event, labeled with
a ``match_type``. The authority check runs before any Player, Club, or
platform link is read; only the player's own Log in with OPEN link
resolves a platform player ID; the app reads, corrects, and voids only
its own direct matches, and corrects or voids them only while it keeps
direct authority. Event matches are unchanged.

Requests go through Django's test client and the full middleware, with
made-up access tokens. Made-up data only.
"""

import secrets
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any
from unittest import mock

import pytest
from django.db import connection
from django.http import Http404
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import (
    ClubFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import api as matches_api
from apps.matches import partner_submissions, workflow
from apps.matches.models import (
    DirectMatchType,
    Match,
    MatchFormat,
    MatchStatus,
    MatchType,
    SubmissionBatch,
)
from apps.matches.permissions import MatchPermissionDenied
from apps.matches.services import record_match
from apps.matches.submission_format import MatchSubmissionIn
from apps.matches.tests.factories import (
    confirmed_by_duplicate,
    direct_application,
    end_direct_trial_for_test,
)
from apps.partners.approval import suspend_application
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
    reviewer,
)
from apps.platform_links import services as links
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()

MATCHES = "/api/v1/partner/matches"
BULK = f"{MATCHES}/bulk"
CHECK = f"{BULK}/check"
PLAYED_ON = date(2026, 6, 1)
OWN_ID = "made-up-own-5120"
ORGANIZER_ID = "made-up-organizer-6631"
_counter = iter(range(1, 10_000))


def _token(
    application: PartnerApplication, scope: str = "matches:read matches:write"
) -> str:
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=application,
        scope=scope,
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw


def _headers(application: PartnerApplication) -> dict[str, str]:
    return {"Authorization": f"Bearer {_token(application)}"}


def _post(
    application: PartnerApplication, body: dict[str, Any], path: str = MATCHES
) -> "Response":
    return Client().post(
        path, body, content_type="application/json", headers=_headers(application)
    )


def _get(application: PartnerApplication, path: str) -> "Response":
    return Client().get(path, headers=_headers(application))


def _patch(
    application: PartnerApplication, code: str, body: dict[str, Any]
) -> "Response":
    return Client().patch(
        f"{MATCHES}/{code}",
        body,
        content_type="application/json",
        headers=_headers(application),
    )


def _delete(application: PartnerApplication, code: str) -> "Response":
    return Client().delete(f"{MATCHES}/{code}", headers=_headers(application))


def _payload(players: list[Player], **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "external_id": f"made-up-direct-{next(_counter)}",
        "match_type": "league",
        "played_on": PLAYED_ON.isoformat(),
        "format": "singles",
        "team_a": [{"code": players[0].public_code}],
        "team_b": [{"code": players[1].public_code}],
        "games": [{"team_a": 11, "team_b": 7}],
    }
    values.update(overrides)
    return values


def _fields(response: "Response") -> set[tuple[str, str]]:
    return {(item["field"], item["code"]) for item in response.json()["errors"]}


def _items(error: dict[str, Any]) -> list[tuple[str, str, str]]:
    return [(item["field"], item["code"], item["message"]) for item in error["errors"]]


def _withdraw(application: PartnerApplication) -> None:
    """End direct authority as a withdrawal does (test setup only)."""
    application.direct_approved_at = None
    application.direct_approved_by = None
    application.save(update_fields=["direct_approved_at", "direct_approved_by"])


def _never(*args: object, **kwargs: object) -> Any:
    raise AssertionError("The platform player resolver was asked for.")


@pytest.fixture
def app() -> PartnerApplication:
    return direct_application()


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


def _granted_event(application: PartnerApplication) -> Event:
    organizer = verified_organizer()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )
    event: Event = EventFactory.create(organizer=organizer)
    return event


def _submitted(application: PartnerApplication, players: list[Player]) -> str:
    response = _post(application, _payload(players))
    assert response.status_code == 201, response.json()
    code: str = response.json()["code"]
    return code


# Submission


def test_a_direct_match_answers_201_pending_with_no_event(
    app: PartnerApplication, players: list[Player]
) -> None:
    body = _payload(players)

    response = _post(app, body)

    assert response.status_code == 201
    data = response.json()
    assert data["status"] == "pending"
    assert data["event"] is None
    assert data["club"] is None
    assert data["held"] is False
    assert data["correction"] is None
    assert data["external_id"] == body["external_id"]
    match = Match.objects.get(public_code=data["code"])
    assert match.event_id is None
    assert match.submitted_by_application_id == app.pk
    assert match.match_type == MatchType.LEAGUE
    assert match.status == MatchStatus.PENDING


@pytest.mark.parametrize("match_type", DirectMatchType.values)
def test_the_answer_and_the_reads_show_the_match_type(
    match_type: str, app: PartnerApplication, players: list[Player]
) -> None:
    """The label the app sent, in the 201, both reads, and a correction."""
    sent = _post(app, _payload(players, match_type=match_type))
    code = sent.json()["code"]

    single = _get(app, f"{MATCHES}/{code}")
    (listed,) = _get(app, MATCHES).json()["items"]
    end_direct_trial_for_test(app)
    corrected = _patch(
        app,
        code,
        {
            "played_on": PLAYED_ON.isoformat(),
            "format": "singles",
            "games": [{"team_a": 11, "team_b": 3}],
        },
    )

    assert corrected.status_code == 200
    for body in (sent.json(), single.json(), listed, corrected.json()):
        assert body["match_type"] == match_type
        assert body["event"] is None


def test_an_event_match_shows_the_events_kind_as_its_type(
    app: PartnerApplication, players: list[Player]
) -> None:
    event = _granted_event(app)
    body = _payload(players, event=event.public_code)
    del body["match_type"]

    response = _post(app, body)

    assert response.status_code == 201
    assert response.json()["match_type"] == event.kind


def test_a_confirmed_self_report_answers_with_its_own_type(
    app: PartnerApplication, players: list[Player]
) -> None:
    event = _granted_event(app)
    report = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:2],
        games=((11, 7),),
        played_on=PLAYED_ON,
        submitted_by_user=players[0].account,
    ).match
    confirmed_by_duplicate(report, app)
    body = _payload(players, event=event.public_code)
    del body["match_type"]

    response = _post(app, body)

    assert response.status_code == 200
    assert response.json()["match_type"] == MatchType.SELF_REPORTED


def test_no_partner_answer_names_the_app(players: list[Player]) -> None:
    """The app knows its own name: only the players' reads show it (#561)."""
    name = "Zanzibarro Quillfeather Ladder"
    application = direct_application(name=name)
    code = _submitted(application, players)

    for path in (MATCHES, f"{MATCHES}/{code}"):
        content = _get(application, path).content.decode()
        assert code in content
        assert name not in content
        assert "sent_by_app" not in content


def test_an_explicit_null_event_is_a_direct_match(
    app: PartnerApplication, players: list[Player]
) -> None:
    response = _post(app, _payload(players, event=None))

    assert response.status_code == 201
    assert response.json()["event"] is None


@pytest.mark.parametrize("label", [value.value for value in DirectMatchType])
def test_each_direct_label_is_stored(
    app: PartnerApplication, players: list[Player], label: str
) -> None:
    response = _post(app, _payload(players, match_type=label))

    assert response.status_code == 201
    assert Match.objects.get(public_code=response.json()["code"]).match_type == label


def test_no_match_type_is_match_type_required(
    app: PartnerApplication, players: list[Player]
) -> None:
    body = _payload(players)
    del body["match_type"]

    response = _post(app, body)

    assert response.status_code == 422
    assert _fields(response) == {("body.match_type", "match_type_required")}
    assert not Match.objects.exists()


@pytest.mark.parametrize("label", ["self_reported", "friendly"])
def test_a_label_outside_the_direct_types_is_a_422_on_match_type(
    app: PartnerApplication, players: list[Player], label: str
) -> None:
    response = _post(app, _payload(players, match_type=label))
    # The code any other refused choice gets, such as a ``format``.
    bad_format = _post(app, _payload(players, format="quads"))

    assert response.status_code == 422
    (format_code,) = {item["code"] for item in bad_format.json()["errors"]}
    assert _fields(response) == {("body.match_type", format_code)}
    assert label not in response.content.decode()
    assert not Match.objects.exists()


FORMAT_MESSAGE = "Input should be 'singles' or 'doubles'"
MATCH_TYPE_MESSAGE = "Input should be 'tournament', 'league' or 'rec_verified'"
# A field, a value outside its choices, and the message the item keeps.
BAD_CHOICES = [
    pytest.param("format", "quads", FORMAT_MESSAGE, id="format"),
    pytest.param("match_type", "friendly", MATCH_TYPE_MESSAGE, id="made-up-label"),
    pytest.param("match_type", "self_reported", MATCH_TYPE_MESSAGE, id="self-reported"),
]


@pytest.mark.parametrize(("field", "value", "message"), BAD_CHOICES)
def test_a_bad_choice_is_invalid_choice_on_a_single_submission(
    app: PartnerApplication, players: list[Player], field: str, value: str, message: str
) -> None:
    response = _post(app, _payload(players, **{field: value}))

    assert response.status_code == 422
    assert _items(response.json()) == [(f"body.{field}", "invalid_choice", message)]
    assert value not in response.content.decode()
    assert not Match.objects.exists()


@pytest.mark.parametrize("path", [BULK, CHECK])
@pytest.mark.parametrize(("field", "value", "message"), BAD_CHOICES)
def test_a_bad_choice_is_invalid_choice_in_a_bulk_request(
    app: PartnerApplication,
    players: list[Player],
    path: str,
    field: str,
    value: str,
    message: str,
) -> None:
    items = [_payload(players), _payload(players[2:], **{field: value})]

    response = _post(app, {"matches": items}, path=path)

    assert response.status_code == 200
    (failure,) = response.json()["failed"]
    assert failure["code"] == "validation_error"
    assert _items(failure) == [
        (f"body.matches.1.{field}", "invalid_choice", message),
    ]
    assert value not in response.content.decode()


def test_a_bad_format_is_invalid_choice_on_a_correction(
    app: PartnerApplication, players: list[Player]
) -> None:
    """A correction has no ``match_type``: it keeps the stored one."""
    code = _submitted(app, players)

    response = _patch(app, code, _correction(format="quads"))

    assert response.status_code == 422
    assert _items(response.json()) == [
        ("body.format", "invalid_choice", FORMAT_MESSAGE)
    ]
    assert Match.objects.get().status == MatchStatus.PENDING


def test_a_bad_status_filter_is_invalid_choice(app: PartnerApplication) -> None:
    response = _get(app, f"{MATCHES}?status=made-up-status")

    assert response.status_code == 422
    assert _fields(response) == {("query.status.0", "invalid_choice")}
    assert "made-up-status" not in response.content.decode()


def test_a_match_type_with_an_event_is_match_type_with_event(
    app: PartnerApplication, players: list[Player]
) -> None:
    event = _granted_event(app)

    response = _post(app, _payload(players, event=event.public_code))

    assert response.status_code == 422
    assert _fields(response) == {("body.match_type", "match_type_with_event")}
    assert not Match.objects.exists()


def test_an_event_match_from_the_same_app_is_unchanged(
    app: PartnerApplication, players: list[Player]
) -> None:
    event = _granted_event(app)
    body = _payload(players, event=event.public_code)
    del body["match_type"]

    response = _post(app, body)

    assert response.status_code == 201
    data = response.json()
    assert data["status"] == "confirmed"
    assert data["event"] == event.public_code
    match = Match.objects.get(public_code=data["code"])
    assert match.match_type == event.kind


# The authority check comes first


def _no_authority() -> PartnerApplication:
    return approved_application(ScopeSet.SUBMITTER)


def _pending_first() -> PartnerApplication:
    application = approved_application(ScopeSet.SUBMITTER)
    application.direct_first_approved_at = timezone.now()
    application.direct_first_approved_by = UserFactory.create()
    application.save(
        update_fields=["direct_first_approved_at", "direct_first_approved_by"]
    )
    return application


def _withdrawn() -> PartnerApplication:
    application = direct_application()
    _withdraw(application)
    return application


REFUSED = {
    "no_authority": _no_authority,
    "pending_first": _pending_first,
    "withdrawn": _withdrawn,
}


def _refused_bodies(players: list[Player]) -> list[dict[str, Any]]:
    """Bodies that would fail resolution with 422 if it ran: an unknown
    player code, and an unmapped platform player ID."""
    return [
        _payload(players, team_a=[{"code": "P-ZZZZZZZZ"}]),
        _payload(players, team_b=[{"platform_player_id": ORGANIZER_ID}]),
    ]


@pytest.mark.parametrize("shape", sorted(REFUSED))
def test_a_refused_app_gets_403_before_any_lookup(
    shape: str, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    application = REFUSED[shape]()
    monkeypatch.setattr(matches_api, "platform_player_resolver", _never)

    for body in _refused_bodies(players):
        response = _post(application, body)
        assert response.status_code == 403
        assert response.json()["code"] == "forbidden"
    assert not Match.objects.exists()


def test_a_club_on_a_direct_match_is_403_before_any_lookup(
    app: PartnerApplication, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(matches_api, "platform_player_resolver", _never)
    club = ClubFactory.create()

    for body in _refused_bodies(players):
        for code in (club.public_code, "C-ZZZZZZZZ"):
            response = _post(app, {**body, "club": code})
            assert response.status_code == 403
            assert response.json()["code"] == "forbidden"
    assert not Match.objects.exists()


@pytest.mark.parametrize("path", [BULK, CHECK])
@pytest.mark.parametrize("shape", sorted(REFUSED))
def test_bulk_and_check_refuse_each_item_with_403_before_any_lookup(
    path: str, shape: str, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    application = REFUSED[shape]()
    monkeypatch.setattr(matches_api, "platform_player_resolver", _never)
    items = _refused_bodies(players)

    response = _post(application, {"matches": items}, path=path)

    assert response.status_code == 200
    data = response.json()
    assert [item["code"] for item in data["failed"]] == ["forbidden", "forbidden"]
    assert [item["errors"] for item in data["failed"]] == [[], []]
    assert not Match.objects.exists()
    assert not SubmissionBatch.objects.exists()


@pytest.mark.parametrize("path", [BULK, CHECK])
def test_bulk_and_check_refuse_a_club_with_403(
    path: str,
    app: PartnerApplication,
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(matches_api, "platform_player_resolver", _never)
    club = ClubFactory.create()
    items = [{**body, "club": club.public_code} for body in _refused_bodies(players)]

    response = _post(app, {"matches": items}, path=path)

    assert [item["code"] for item in response.json()["failed"]] == [
        "forbidden",
        "forbidden",
    ]


def _check(application: PartnerApplication, body: dict[str, Any]) -> None:
    partner_submissions.check_partner_submission(
        application,
        MatchSubmissionIn.model_validate(body),
        resolver=_never,
        prefix="body",
    )


def test_a_suspended_or_narrowed_app_is_refused_before_any_lookup(
    players: list[Player],
) -> None:
    # A suspended app's token, and a read-only Scope Set's write token,
    # never pass PartnerAuth; the check refuses them on its own too.
    suspended = direct_application()
    suspended.suspended_at = timezone.now()
    suspended.save(update_fields=["suspended_at"])
    narrowed = direct_application()
    narrowed.scope_set = ScopeSet.READ_ONLY
    narrowed.save(update_fields=["scope_set"])

    for application in (suspended, narrowed):
        for body in _refused_bodies(players):
            with pytest.raises(MatchPermissionDenied):
                _check(application, body)


# Players


def _own_link(application: PartnerApplication, player: Player, value: str) -> None:
    account = player.account
    assert isinstance(account, User)
    links.link_by_player_token(application, account, value)


def _organizer_link(application: PartnerApplication, player: Player) -> None:
    organizer = verified_organizer()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )
    member: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    for step in (links.create_link, links.confirm_link):
        step(
            member,
            organizer.pk,
            client_id=application.client_id,
            platform_player_id=ORGANIZER_ID,
            player_code=player.public_code,
        )


def test_the_players_own_link_resolves_and_is_shown(
    app: PartnerApplication, players: list[Player]
) -> None:
    _own_link(app, players[0], OWN_ID)
    _organizer_link(app, players[1])

    response = _post(
        app,
        _payload(
            players,
            team_a=[{"platform_player_id": OWN_ID}],
            team_b=[{"code": players[1].public_code}],
        ),
    )

    assert response.status_code == 201
    data = response.json()
    assert data["team_a"] == [
        {"code": players[0].public_code, "platform_player_id": OWN_ID}
    ]
    # An Organizer's link is never shown on a direct match.
    assert data["team_b"] == [
        {"code": players[1].public_code, "platform_player_id": None}
    ]


def test_an_organizer_link_is_unmapped_player_without_the_id(
    app: PartnerApplication, players: list[Player]
) -> None:
    _organizer_link(app, players[1])

    response = _post(
        app, _payload(players, team_b=[{"platform_player_id": ORGANIZER_ID}])
    )

    assert response.status_code == 422
    assert _fields(response) == {("body.team_b.0", "unmapped_player")}
    assert ORGANIZER_ID not in response.content.decode()
    assert not Match.objects.exists()


def test_an_inactive_account_is_unmapped_player(
    app: PartnerApplication, players: list[Player]
) -> None:
    _own_link(app, players[0], OWN_ID)
    account = players[0].account
    assert isinstance(account, User)
    account.is_active = False
    account.save(update_fields=["is_active"])

    response = _post(app, _payload(players, team_a=[{"platform_player_id": OWN_ID}]))

    assert response.status_code == 422
    assert _fields(response) == {("body.team_a.0", "unmapped_player")}
    assert OWN_ID not in response.content.decode()


# Bulk


def test_bulk_records_mixed_items_in_one_batch(
    app: PartnerApplication, players: list[Player]
) -> None:
    event = _granted_event(app)
    event_item = _payload(players[2:], event=event.public_code)
    del event_item["match_type"]
    no_type = _payload(players[:2], games=[{"team_a": 11, "team_b": 2}])
    del no_type["match_type"]
    items = [_payload(players[:2]), event_item, no_type]

    with mock.patch.object(partner_submissions, "schedule_batch_notices") as notices:
        response = _post(app, {"matches": items}, path=BULK)

    data = response.json()
    assert len(data["succeeded"]) == 2
    assert [item["code"] for item in data["failed"]] == ["validation_error"]
    assert data["failed"][0]["errors"][0]["field"] == "body.matches.2.match_type"
    batch = SubmissionBatch.objects.get()
    assert notices.call_count == 1
    assert notices.call_args.args == (batch.pk,)
    recorded = Match.objects.filter(submission_batch=batch)
    assert {match.event_id for match in recorded} == {None, event.pk}
    direct = recorded.get(event__isnull=True)
    assert direct.status == MatchStatus.PENDING
    assert direct.match_type == MatchType.LEAGUE


def test_the_bulk_check_passes_a_direct_match_and_writes_nothing(
    app: PartnerApplication, players: list[Player]
) -> None:
    no_type = _payload(players)
    del no_type["match_type"]

    response = _post(app, {"matches": [_payload(players), no_type]}, path=CHECK)

    data = response.json()
    assert len(data["passed"]) == 1
    assert data["failed"][0]["errors"][0]["field"] == "body.matches.1.match_type"
    assert not Match.objects.exists()


# Reads


def test_get_and_list_show_the_direct_match(
    app: PartnerApplication, players: list[Player]
) -> None:
    _own_link(app, players[0], OWN_ID)
    _organizer_link(app, players[1])
    code = _submitted(app, players)

    got = _get(app, f"{MATCHES}/{code}")
    listed = _get(app, MATCHES)

    assert got.status_code == 200
    data = got.json()
    assert (data["event"], data["status"], data["held"], data["correction"]) == (
        None,
        "pending",
        False,
        None,
    )
    assert data["team_a"][0]["platform_player_id"] == OWN_ID
    assert data["team_b"][0]["platform_player_id"] is None
    assert listed.json()["items"] == [data]


def test_another_apps_direct_match_is_404_and_not_listed(
    app: PartnerApplication, players: list[Player]
) -> None:
    code = _submitted(app, players)
    other = direct_application()

    assert _get(other, f"{MATCHES}/{code}").status_code == 404
    assert _get(other, MATCHES).json()["items"] == []
    assert _patch(other, code, _correction()).status_code == 404
    assert _delete(other, code).status_code == 404
    assert Match.objects.get(public_code=code).status == MatchStatus.PENDING


def test_a_suspended_application_changes_nothing_and_its_trial_match_waits(
    app: PartnerApplication, players: list[Player]
) -> None:
    """Every write is refused, and the players can still confirm (#559)."""
    code = _post(app, _payload(players)).json()["code"]
    suspend_application(app, actor=reviewer(), reason="Made-up reason.")

    # A token made after the suspension: the application itself is refused.
    for response in (
        _post(app, _payload(players, games=[{"team_a": 11, "team_b": 2}])),
        _patch(app, code, _correction()),
        _delete(app, code),
    ):
        assert response.status_code == 401

    match = Match.objects.get()
    assert (match.public_code, match.status) == (code, MatchStatus.PENDING)
    for player in players[:2]:
        workflow.confirm_match(match, actor=player.account)
    match.refresh_from_db()
    assert match.status == MatchStatus.CONFIRMED


def _list_queries(application: PartnerApplication) -> int:
    with CaptureQueriesContext(connection) as queries:
        response = _get(application, MATCHES)
    assert response.status_code == 200
    return len(queries)


def test_a_mixed_page_runs_a_fixed_number_of_queries() -> None:
    one = direct_application()
    _submitted(one, [PlayerFactory.create() for _ in range(2)])
    mixed = direct_application()
    for _ in range(3):
        squad = [PlayerFactory.create() for _ in range(2)]
        _own_link(mixed, squad[0], f"made-up-own-{next(_counter)}")
        _submitted(mixed, squad)
    for _ in range(2):
        event = _granted_event(mixed)
        body = _payload([PlayerFactory.create() for _ in range(2)])
        body["event"] = event.public_code
        del body["match_type"]
        assert _post(mixed, body).status_code == 201

    assert _list_queries(mixed) == _list_queries(one)


# Corrections and voids


def workflow_self_report(players: list[Player]) -> str:
    """A pending self-submission, a match with no Event no app sent."""
    recorded = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:2],
        games=[(11, 7)],
        played_on=PLAYED_ON,
        submitted_by_user=players[0].account,
    )
    return recorded.match.public_code


def _correction(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "played_on": PLAYED_ON.isoformat(),
        "format": "singles",
        "games": [{"team_a": 11, "team_b": 9}],
    }
    values.update(overrides)
    return values


def test_a_correction_is_pending_and_keeps_type_app_and_external_id(
    app: PartnerApplication, players: list[Player]
) -> None:
    body = _payload(players, match_type="rec_verified")
    original = _post(app, body).json()["code"]
    end_direct_trial_for_test(app)
    _own_link(app, players[2], OWN_ID)

    response = _patch(
        app, original, _correction(team_b=[{"platform_player_id": OWN_ID}])
    )

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "pending"
    assert data["event"] is None
    assert data["team_b"] == [
        {"code": players[2].public_code, "platform_player_id": OWN_ID}
    ]
    corrected = Match.objects.get(public_code=data["code"])
    assert corrected.match_type == MatchType.REC_VERIFIED
    assert corrected.submitted_by_application_id == app.pk
    assert corrected.external_id == body["external_id"]
    assert corrected.event_id is None
    old = _get(app, f"{MATCHES}/{original}").json()
    assert (old["status"], old["correction"]) == ("voided", data["code"])


def test_a_correction_refuses_an_organizer_link(
    app: PartnerApplication, players: list[Player]
) -> None:
    code = _submitted(app, players)
    end_direct_trial_for_test(app)
    _organizer_link(app, players[2])

    response = _patch(
        app, code, _correction(team_b=[{"platform_player_id": ORGANIZER_ID}])
    )

    assert response.status_code == 422
    assert _fields(response) == {("body.team_b.0", "unmapped_player")}
    assert ORGANIZER_ID not in response.content.decode()


def test_a_void_answers_204(app: PartnerApplication, players: list[Player]) -> None:
    code = _submitted(app, players)
    end_direct_trial_for_test(app)

    response = _delete(app, code)

    assert response.status_code == 204
    assert Match.objects.get(public_code=code).status == MatchStatus.VOIDED


def test_a_disputed_direct_match_is_409_before_any_lookup(
    app: PartnerApplication, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    code = _submitted(app, players)
    workflow.dispute_match(
        Match.objects.get(public_code=code), actor=players[0].account
    )
    monkeypatch.setattr(matches_api, "platform_player_resolver", _never)

    patched = _patch(
        app,
        code,
        _correction(team_b=[{"code": "P-ZZZZZZZZ"}], reason="Made-up reason."),
    )
    deleted = Client().delete(
        f"{MATCHES}/{code}",
        {"reason": "Made-up reason."},
        content_type="application/json",
        headers=_headers(app),
    )

    assert patched.status_code == 409
    assert patched.json()["code"] == "conflict"
    assert deleted.status_code == 409
    assert deleted.json()["code"] == "conflict"
    assert Match.objects.get(public_code=code).status == MatchStatus.DISPUTED


def test_after_withdrawal_submit_is_403_changes_404_and_reads_200(
    app: PartnerApplication, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    code = _submitted(app, players)
    _withdraw(app)
    monkeypatch.setattr(matches_api, "platform_player_resolver", _never)

    submitted = _post(app, _payload(players[2:]))
    patched = _patch(app, code, _correction(team_b=[{"code": "P-ZZZZZZZZ"}]))
    deleted = _delete(app, code)
    got = _get(app, f"{MATCHES}/{code}")

    assert submitted.status_code == 403
    assert patched.status_code == 404
    assert deleted.status_code == 404
    assert got.status_code == 200
    assert got.json()["status"] == "pending"
    assert _get(app, MATCHES).json()["items"][0]["code"] == code
    assert Match.objects.get(public_code=code).status == MatchStatus.PENDING


def test_after_suspension_or_narrowing_changes_are_404() -> None:
    # PartnerAuth refuses these apps' write tokens first; the view's own
    # check refuses them too.
    for change in ("suspended_at", "scope_set"):
        application = direct_application()
        code = _submitted(application, [PlayerFactory.create() for _ in range(2)])
        if change == "suspended_at":
            application.suspended_at = timezone.now()
        else:
            application.scope_set = ScopeSet.READ_ONLY
        application.save(update_fields=[change])

        with pytest.raises(Http404):
            matches_api._changeable_match(application, code)


def test_an_app_never_changes_another_submitters_no_event_match(
    app: PartnerApplication, players: list[Player]
) -> None:
    others = [
        _submitted(direct_application(), players),
        workflow_self_report(players[2:]),
    ]

    for code in others:
        with pytest.raises(Http404):
            matches_api._changeable_match(app, code)
