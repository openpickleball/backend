"""The Organizers a Partner Application acts for, at
GET /api/v1/partner/organizers (#231, ADR 0118). Made-up data only."""

import secrets
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerFactory, verified_organizer
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    PartnerApplicationFactory,
    approve,
    approved_application,
    linking_application,
)
from config.api import api

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

URL = "/api/v1/partner/organizers"
AccessToken = get_access_token_model()


def _token(
    application: PartnerApplication, scope: str, *, user: User | None = None
) -> str:
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=application,
        user=user,
        scope=scope,
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw


def _get(raw: str) -> "Response":
    return Client().get(URL, headers={"Authorization": f"Bearer {raw}"})


@pytest.mark.django_db
@pytest.mark.parametrize("scope", ["matches:write", "matches:read"])
def test_either_scope_lists_owner_and_granting_organizers(scope: str) -> None:
    owner = OrganizerFactory.create(name="Made-up Owner Name")
    application = approve(PartnerApplicationFactory.create(organizer=owner))
    granting = verified_organizer(name="Made-up Granting Name")
    grant = OrganizerApplicationGrantFactory.create(
        organizer=granting, application=application
    )
    OrganizerApplicationGrantFactory.create()  # another application's grant

    response = _get(_token(application, scope))

    assert response.status_code == 200
    body = response.json()
    # The API gives milliseconds.
    granted_at = datetime.fromisoformat(body[1].pop("granted_at"))
    assert abs(granted_at - grant.created_at) < timedelta(milliseconds=1)
    assert body == [
        {
            "organizer": owner.public_code,
            "relation": "owner",
            "verified": False,
            "granted_at": None,
        },
        {
            "organizer": granting.public_code,
            "relation": "grant",
            "verified": True,
        },
    ]
    assert "Made-up" not in response.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize("scope", ["ratings:read", "webhooks:manage"])
def test_a_token_with_neither_scope_gets_403(scope: str) -> None:
    response = _get(_token(approved_application(), scope))

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"


@pytest.mark.django_db
def test_a_players_token_gets_403_even_when_it_names_both_scopes() -> None:
    # A Log in with OPEN token (#75) holds only the linking scopes, even
    # for a granted submitter application.
    application = linking_application(scope_set=ScopeSet.SUBMITTER)
    OrganizerApplicationGrantFactory.create(
        organizer=verified_organizer(), application=application
    )
    raw = _token(
        application,
        "profile:read matches:write matches:read",
        user=UserFactory.create(),
    )

    response = _get(raw)

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"
    assert _get(_token(application, "matches:read")).status_code == 200


@pytest.mark.django_db
def test_a_read_only_application_holds_neither_scope() -> None:
    application = approved_application(ScopeSet.READ_ONLY)

    assert _get(_token(application, "ratings:read")).status_code == 403


@pytest.mark.django_db
def test_an_unapproved_application_gets_401() -> None:
    response = _get(_token(PartnerApplicationFactory.create(), "matches:read"))

    assert response.status_code == 401


@pytest.mark.django_db
def test_a_platform_with_no_grant_gets_an_empty_list() -> None:
    assert _get(_token(approved_application(), "matches:read")).json() == []


def test_the_document_lists_both_scope_alternatives() -> None:
    operation = api.get_openapi_schema(path_prefix="/api/v1/")["paths"][
        "/api/v1/partner/organizers"
    ]["get"]

    assert operation["operationId"] == "list_partner_organizers"
    assert operation["security"] == [
        {"PartnerAuth": ["matches:write"]},
        {"PartnerAuth": ["matches:read"]},
    ]
    assert 429 in operation["responses"]


@pytest.mark.django_db
def test_another_applications_owner_is_not_listed() -> None:
    owner = OrganizerFactory.create()
    owned = approve(PartnerApplicationFactory.create(organizer=owner))
    unowned = approve(PartnerApplicationFactory.create())

    assert _get(_token(unowned, "matches:read")).json() == []
    (row,) = _get(_token(owned, "matches:read")).json()
    assert row["organizer"] == owner.public_code
