"""An application marked ``is_sandbox`` acts only in a sandbox (#74, ADR 0114).

Production keeps ``is_sandbox`` as "never approved for production": the
approval service sets it to False. A row still marked ``is_sandbox`` that
somehow holds an approval never gets or uses a token, and never submits
or changes a Match, unless the deployment is a sandbox
(``settings.OPEN_SANDBOX``). In a sandbox, ``sandbox_setup``'s approved
application acts like an approved production one. Secrets are made up.
"""

import base64
import secrets
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.test import Client, override_settings
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.clubs.tests.factories import verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.permissions import can_change_match, can_submit_for_event
from apps.matches.tests.factories import MatchFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import approve, approved_application

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()

SECRET = "made-up-client-secret-for-tests-only"
TOKEN_URL = "/oauth/token/"
LIST_URL = "/api/v1/partner/matches"


def _sandbox_application(**kwargs: Any) -> PartnerApplication:
    """Approved, but still marked as a sandbox application, as
    ``sandbox_setup`` leaves its application."""
    kwargs.setdefault("client_secret", SECRET)
    application = approved_application(**kwargs)
    application.is_sandbox = True
    application.save(update_fields=["is_sandbox"])
    return application


def _token_request(application: PartnerApplication) -> "Response":
    pair = f"{application.client_id}:{SECRET}".encode()
    return Client().post(
        TOKEN_URL,
        {"grant_type": "client_credentials", "scope": "matches:read"},
        headers={"Authorization": f"Basic {base64.b64encode(pair).decode()}"},
    )


def _stored_token(application: PartnerApplication) -> str:
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=application,
        scope="matches:read",
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw


@pytest.fixture
def event() -> Event:
    made: Event = EventFactory.create(organizer=verified_organizer())
    return made


# The approve() test helper mirrors the approval service.


def test_the_approve_helper_takes_the_application_out_of_the_sandbox() -> None:
    application = approved_application()

    application.refresh_from_db()
    assert application.is_sandbox is False


def test_the_approve_helper_writes_is_sandbox_on_a_sandbox_row() -> None:
    application = _sandbox_application()

    approve(application)

    application.refresh_from_db()
    assert application.is_sandbox is False


# is_approved.


@override_settings(OPEN_SANDBOX=False)
def test_an_approved_sandbox_row_is_not_approved_outside_a_sandbox() -> None:
    assert _sandbox_application().is_approved is False


@override_settings(OPEN_SANDBOX=True)
def test_an_approved_sandbox_row_is_approved_in_a_sandbox() -> None:
    assert _sandbox_application().is_approved is True


@pytest.mark.parametrize("sandbox", [False, True])
def test_a_production_application_is_approved_either_way(sandbox: bool) -> None:
    application = approved_application()

    with override_settings(OPEN_SANDBOX=sandbox):
        assert application.is_approved is True


# The token endpoint.


@override_settings(OPEN_SANDBOX=False)
def test_the_token_endpoint_refuses_a_sandbox_row_outside_a_sandbox() -> None:
    response = _token_request(_sandbox_application())

    assert response.status_code == 400, response.content
    assert response.json()["error"] == "unauthorized_client"
    assert "access_token" not in response.json()
    assert AccessToken.objects.count() == 0


@override_settings(OPEN_SANDBOX=True)
def test_the_token_endpoint_issues_to_a_sandbox_row_in_a_sandbox() -> None:
    application = _sandbox_application()

    response = _token_request(application)

    assert response.status_code == 200, response.content
    assert response.json()["scope"] == "matches:read"
    assert AccessToken.objects.get().application_id == application.pk


# PartnerAuth.


def test_partner_auth_refuses_a_sandbox_token_outside_a_sandbox() -> None:
    raw = _stored_token(_sandbox_application())

    with override_settings(OPEN_SANDBOX=False):
        response = Client().get(LIST_URL, headers={"Authorization": f"Bearer {raw}"})

    assert response.status_code == 401
    assert response["WWW-Authenticate"] == 'Bearer realm="OPEN", error="invalid_token"'


def test_partner_auth_accepts_a_sandbox_token_in_a_sandbox() -> None:
    raw = _stored_token(_sandbox_application())

    with override_settings(OPEN_SANDBOX=True):
        response = Client().get(LIST_URL, headers={"Authorization": f"Bearer {raw}"})

    assert response.status_code == 200, response.content


# Match permissions, read from the database.


def test_a_sandbox_row_may_not_submit_outside_a_sandbox(event: Event) -> None:
    application = _sandbox_application(organizer=event.organizer)

    with override_settings(OPEN_SANDBOX=False):
        assert can_submit_for_event(application, event) is False


def test_a_sandbox_row_may_submit_in_a_sandbox(event: Event) -> None:
    application = _sandbox_application(organizer=event.organizer)

    with override_settings(OPEN_SANDBOX=True):
        assert can_submit_for_event(application, event) is True


def test_a_stale_instance_does_not_pass_the_database_check(event: Event) -> None:
    """The instance says production; the stored row is a sandbox row."""
    application = _sandbox_application(organizer=event.organizer)
    application.is_sandbox = False

    with override_settings(OPEN_SANDBOX=False):
        assert can_submit_for_event(application, event) is False


def test_a_sandbox_row_may_not_change_its_match_outside_a_sandbox(
    event: Event,
) -> None:
    application = _sandbox_application(organizer=event.organizer)
    match = MatchFactory.create(
        by_application=True, event=event, submitted_by_application=application
    )

    with override_settings(OPEN_SANDBOX=False):
        assert can_change_match(application, match) is False
    with override_settings(OPEN_SANDBOX=True):
        assert can_change_match(application, match) is True
