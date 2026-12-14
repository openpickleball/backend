"""A Club's application grants at /api/v1/clubs/{code}/application-grants
(#556).

Requests go through Django's test client and the full middleware. Made-up
data only.
"""

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest import mock

import pytest
from allauth.account.authentication import AUTHENTICATION_METHODS_SESSION_KEY
from django.core.cache import cache
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory, ClubRoleFactory
from apps.matches.tests.factories import direct_application
from apps.partners import club_api
from apps.partners.club_grants import ALREADY_GRANTED_MESSAGE
from apps.partners.grants import UNKNOWN_APPLICATION_MESSAGE
from apps.partners.models import ClubApplicationGrant
from apps.partners.tests.factories import (
    ClubApplicationGrantFactory,
    approved_application,
)
from apps.public_ids.codes import CodeType, generate

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    """The API throttles use the cache."""
    cache.clear()
    yield
    cache.clear()


def _admin(club: Club, *, mfa: bool = True) -> User:
    account: User = UserFactory.create(mfa=mfa)
    ClubRoleFactory.create(club=club, account=account)
    return account


def _client(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _path(club: Club | str) -> str:
    code = club if isinstance(club, str) else club.public_code
    return f"/api/v1/clubs/{code}/application-grants"


def _grant(client: Client, club: Club | str, application: object) -> "Response":
    return client.post(
        _path(club), {"application": application}, content_type="application/json"
    )


def _remove(client: Client, club: Club | str, client_id: str) -> "Response":
    return client.delete(f"{_path(club)}/{client_id}")


def _three(client: Client, club: Club | str, client_id: str) -> "list[Response]":
    return [
        client.get(_path(club)),
        _grant(client, club, client_id),
        _remove(client, club, client_id),
    ]


@pytest.fixture
def club() -> Club:
    made: Club = ClubFactory.create()
    return made


@pytest.fixture
def client_(club: Club) -> Client:
    return _client(_admin(club))


def test_an_admin_grants_lists_and_removes(club: Club, client_: Client) -> None:
    application = direct_application()

    assert client_.get(_path(club)).json() == []
    created = _grant(client_, club, application.client_id)
    listed = client_.get(_path(club))

    assert created.status_code == 201, created.content
    assert listed.status_code == 200
    body = created.json()
    assert listed.json() == [body]
    granted_at = datetime.fromisoformat(body.pop("granted_at"))
    stored = ClubApplicationGrant.objects.get().created_at
    assert abs(granted_at - stored) < timedelta(milliseconds=1)
    assert body == {
        "application": application.client_id,
        "name": application.name,
        "status": "active",
    }

    assert _remove(client_, club, application.client_id).status_code == 204
    assert client_.get(_path(club)).json() == []
    actions = AuditEvent.objects.filter(
        action__startswith="club_application_grant."
    ).order_by("id")
    assert [event.action for event in actions] == [
        AuditAction.CLUB_APPLICATION_GRANT_ADD,
        AuditAction.CLUB_APPLICATION_GRANT_REMOVE,
    ]


def test_anyone_else_gets_the_unknown_clubs_404(club: Club) -> None:
    granted = ClubApplicationGrantFactory.create(
        club=club, application=direct_application()
    )
    client_id = granted.application.client_id
    outsider = _client(UserFactory.create(mfa=True))
    elsewhere = _client(_admin(ClubFactory.create()))

    answers = [
        *_three(outsider, generate(CodeType.CLUB), client_id),
        *_three(outsider, club, client_id),
        *_three(elsewhere, club, client_id),
    ]

    assert {response.status_code for response in answers} == {404}
    assert len({response.content for response in answers}) == 1
    assert ClubApplicationGrant.objects.count() == 1


def test_signed_out_is_401(club: Club) -> None:
    answers = _three(Client(), club, "made-up-client")

    assert {response.status_code for response in answers} == {401}


def test_without_mfa_it_is_mfa_required_before_any_lookup(club: Club) -> None:
    client = _client(_admin(club, mfa=False))

    with mock.patch.object(club_api, "get_by_public_code") as lookup:
        answers = _three(client, club, "made-up-client")

    assert {response.status_code for response in answers} == {403}
    assert {response.json()["code"] for response in answers} == {"mfa_required"}
    lookup.assert_not_called()


def test_a_grant_and_a_removal_need_a_recent_two_factor_step(
    club: Club, client_: Client, settings: Any
) -> None:
    grant = ClubApplicationGrantFactory.create(
        club=club, application=direct_application()
    )
    session = client_.session
    records = session[AUTHENTICATION_METHODS_SESSION_KEY]
    for record in records:
        record["at"] -= settings.ORGANIZER_STEP_UP_SECONDS + 5
    session[AUTHENTICATION_METHODS_SESSION_KEY] = records
    session.save()

    with mock.patch.object(club_api, "get_by_public_code") as lookup:
        answers = [
            _grant(client_, club, direct_application().client_id),
            _remove(client_, club, grant.application.client_id),
        ]

    for response in answers:
        assert response.status_code == 403
        assert response.json()["code"] == "reauthentication_required"
    lookup.assert_not_called()
    assert list(ClubApplicationGrant.objects.all()) == [grant]
    # Reading the list needs no step.
    assert client_.get(_path(club)).status_code == 200


def test_every_refused_client_id_gets_the_same_422(club: Club, client_: Client) -> None:
    sandboxed = direct_application()
    sandboxed.is_sandbox = True
    sandboxed.save(update_fields=["is_sandbox"])
    values = [
        "made-up-unknown-client-id",
        approved_application().client_id,
        sandboxed.client_id,
        "",
        "x" * 256,
        "bad\u0000id",
        12,
        None,
    ]

    answers = [_grant(client_, club, value) for value in values]

    assert {response.status_code for response in answers} == {422}
    assert len({response.content for response in answers}) == 1
    assert answers[0].json()["errors"] == [
        {
            "field": "body.application",
            "code": "invalid",
            "message": UNKNOWN_APPLICATION_MESSAGE,
        }
    ]
    assert not ClubApplicationGrant.objects.exists()


def test_a_repeat_is_409(club: Club, client_: Client) -> None:
    grant = ClubApplicationGrantFactory.create(
        club=club, application=direct_application()
    )

    response = _grant(client_, club, grant.application.client_id)

    assert response.status_code == 409
    assert response.json()["code"] == "already_granted"
    assert response.json()["message"] == ALREADY_GRANTED_MESSAGE


def test_an_extra_key_is_refused(club: Club, client_: Client) -> None:
    response = client_.post(
        _path(club),
        {"application": direct_application().client_id, "club": "x"},
        content_type="application/json",
    )

    assert response.status_code == 422
    assert not ClubApplicationGrant.objects.exists()


def test_removing_an_unknown_grant_is_404(club: Club, client_: Client) -> None:
    assert _remove(client_, club, "made-up-unknown").status_code == 404
    assert _remove(client_, club, direct_application().client_id).status_code == 404
