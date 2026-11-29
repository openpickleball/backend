"""A form the service refuses is a 422 with fixed text, never a 500
(#372 review), so the schema and the service cannot drift into an error
page. Made-up data only."""

import json

import pytest
from allauth.account.models import EmailAddress
from django.test import Client

from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.clubs import self_service
from apps.clubs.models import MemberRole
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    request_form_body,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


def test_an_invalid_form_from_the_service_is_a_422(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organizer = OrganizerFactory.create()
    admin = UserFactory.create()
    EmailAddress.objects.create(
        user=admin, email=admin.email, verified=True, primary=True
    )
    enroll_totp(admin)
    PlayerFactory.create(account=admin)
    OrganizerMemberFactory.create(
        organizer=organizer, account=admin, role=MemberRole.ADMIN
    )

    def refuse(*args: object, **kwargs: object) -> None:
        raise self_service.InvalidRequestForm("Planted MARKER text.")

    monkeypatch.setattr(self_service, "request_verification", refuse)
    client = Client()
    client.force_login(admin)

    response = client.post(
        f"/api/v1/organizer/organizers/{organizer.public_code}/verification-request",
        data=json.dumps(request_form_body()),
        content_type="application/json",
    )

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "validation_error"
    assert body["errors"] == [
        {
            "field": "body",
            "code": "invalid",
            "message": "The verification request form is not valid.",
        }
    ]
    assert "MARKER" not in response.content.decode()
