"""The Clubs that grant a Partner Application, at GET /api/v1/partner/clubs
(#654, ADR 0128 as amended). Made-up data only."""

import secrets
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubOrganizerGrantFactory,
    ClubRoleFactory,
)
from apps.matches.permissions import has_direct_authority
from apps.matches.tests.factories import direct_application
from apps.partners.models import ClubApplicationGrant, PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    ClubApplicationGrantFactory,
    PartnerApplicationFactory,
    approved_application,
    linking_application,
)
from apps.players.tests.factories import PlayerFactory
from config.api import api

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

URL = "/api/v1/partner/clubs"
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


def _get(raw: str, **params: Any) -> "Response":
    return Client().get(URL, params, headers={"Authorization": f"Bearer {raw}"})


def _items(body: dict[str, Any]) -> list[dict[str, Any]]:
    """The page's items, with ``granted_at`` checked present and dropped."""
    items: list[dict[str, Any]] = body["items"]
    for item in items:
        datetime.fromisoformat(item.pop("granted_at"))
    return items


@pytest.mark.django_db
@pytest.mark.parametrize("scope", ["matches:write", "matches:read"])
def test_either_scope_lists_the_granting_clubs(scope: str) -> None:
    application = direct_application()
    first, second = sorted(
        (
            ClubFactory.create(
                name=f"Made-up Club {n}",
                city="Made-up City",
                region="Made-up Region",
            )
            for n in range(2)
        ),
        key=lambda club: club.public_code,
    )
    grant = ClubApplicationGrantFactory.create(club=second, application=application)
    ClubApplicationGrantFactory.create(club=first, application=application)
    ClubApplicationGrantFactory.create(club=first)  # another application's grant
    ClubApplicationGrantFactory.create()  # a Club that granted another only
    ClubOrganizerGrantFactory.create(club=first)
    admin = PlayerFactory.create(first_name="Zebulonadmin", last_name="Madeupson")
    ClubRoleFactory.create(club=first, account=admin.account)

    response = _get(_token(application, scope))

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 2
    # The API gives milliseconds.
    granted_at = datetime.fromisoformat(body["items"][1]["granted_at"])
    assert abs(granted_at - grant.created_at) < timedelta(milliseconds=1)
    assert _items(body) == [
        {"club": first.public_code, "name": first.name},
        {"club": second.public_code, "name": second.name},
    ]
    text = response.content.decode()
    assert "Made-up City" not in text
    assert "Made-up Region" not in text
    assert application.client_id not in text
    assert "Zebulonadmin" not in text
    assert "Madeupson" not in text
    assert admin.public_code not in text


@pytest.mark.django_db
def test_a_removed_grant_is_gone_from_the_next_request() -> None:
    application = direct_application()
    grant = ClubApplicationGrantFactory.create(application=application)
    raw = _token(application, "matches:read")
    assert _get(raw).json()["count"] == 1

    ClubApplicationGrant.objects.filter(pk=grant.pk).delete()

    assert _get(raw).json() == {"items": [], "count": 0}


@pytest.mark.django_db
def test_grants_are_listed_while_the_application_has_no_direct_authority() -> None:
    application = approved_application()
    assert not has_direct_authority(application)
    club = ClubFactory.create()
    ClubApplicationGrantFactory.create(club=club, application=application)

    body = _get(_token(application, "matches:read")).json()

    assert [item["club"] for item in body["items"]] == [club.public_code]


@pytest.mark.django_db
@pytest.mark.parametrize("scope", ["ratings:read", "webhooks:manage"])
def test_a_token_with_neither_scope_gets_403(scope: str) -> None:
    response = _get(_token(approved_application(), scope))

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"


@pytest.mark.django_db
def test_a_players_token_gets_403_even_when_it_names_both_scopes() -> None:
    # A Log in with OPEN token (#75) holds only the linking scopes.
    application = linking_application(scope_set=ScopeSet.SUBMITTER)
    ClubApplicationGrantFactory.create(application=application)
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
def test_an_unapproved_application_gets_401() -> None:
    response = _get(_token(PartnerApplicationFactory.create(), "matches:read"))

    assert response.status_code == 401


@pytest.mark.django_db
def test_no_token_gets_401() -> None:
    assert Client().get(URL).status_code == 401


@pytest.mark.django_db
def test_an_application_with_no_grant_gets_an_empty_page() -> None:
    body = _get(_token(approved_application(), "matches:read")).json()

    assert body == {"items": [], "count": 0}


@pytest.mark.django_db
@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"offset": 2**63}],
)
def test_paging_out_of_bounds_gets_422(params: dict[str, int]) -> None:
    response = _get(_token(approved_application(), "matches:read"), **params)

    assert response.status_code == 422


@pytest.mark.django_db
def test_pages_are_ordered_by_club_code_and_count_every_grant() -> None:
    application = approved_application()
    codes = sorted(
        ClubApplicationGrantFactory.create(application=application).club.public_code
        for _ in range(3)
    )
    raw = _token(application, "matches:read")

    first = _get(raw, limit=2).json()
    rest = _get(raw, limit=2, offset=2).json()

    assert first["count"] == rest["count"] == 3
    assert [item["club"] for item in first["items"] + rest["items"]] == codes


def _list_queries(application: PartnerApplication) -> int:
    raw = _token(application, "matches:read")
    with CaptureQueriesContext(connection) as queries:
        response = _get(raw)
    assert response.status_code == 200
    return len(queries)


@pytest.mark.django_db
def test_the_query_count_is_fixed_whatever_the_page_size() -> None:
    one = approved_application()
    ClubApplicationGrantFactory.create(application=one)
    three = approved_application()
    for _ in range(3):
        ClubApplicationGrantFactory.create(application=three)

    assert _list_queries(three) == _list_queries(one)


def test_the_document_lists_both_scope_alternatives() -> None:
    operation = api.get_openapi_schema(path_prefix="/api/v1/")["paths"][
        "/api/v1/partner/clubs"
    ]["get"]

    assert operation["operationId"] == "list_partner_clubs"
    assert operation["security"] == [
        {"PartnerAuth": ["matches:write"]},
        {"PartnerAuth": ["matches:read"]},
    ]
    assert 429 in operation["responses"]
