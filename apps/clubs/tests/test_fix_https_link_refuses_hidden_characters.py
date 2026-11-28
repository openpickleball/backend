"""An event link or website refuses format and separator characters,
whitespace, and a non-ASCII host (#372 review): a punycode host is
accepted. The API answers the same fixed 422 text. Made-up data only."""

import json

import pytest
from allauth.account.models import EmailAddress
from django.test import Client

from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.clubs.models import MemberRole, OrganizerVerificationRequest
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    request_form_body,
)
from apps.clubs.verification_requests import https_link
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

BAD_LINK = "Give an https link of at most 2000 characters."
REFUSED = [
    "https://exa​mple.com/",
    "https://example.com/‮gro.live",
    "https://example.com/﻿",
    "https://example.com。evil.org/",
    "https://exämple.com/",
    "https://example.com/a b",
    "https://example.com/a b",
    "https://example.com/a b",
    "https://example.com/a\tb",
]


@pytest.mark.parametrize("link", REFUSED)
def test_https_link_refuses_hidden_characters_and_non_ascii_hosts(link: str) -> None:
    assert https_link(link) is None


def test_a_punycode_host_is_accepted() -> None:
    assert https_link("https://xn--exmple-cua.com/") == "https://xn--exmple-cua.com/"


@pytest.mark.parametrize("link", REFUSED)
def test_the_api_refuses_them_with_the_fixed_text(link: str) -> None:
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
    client = Client()
    client.force_login(admin)

    response = client.post(
        f"/api/v1/organizer/organizers/{organizer.public_code}/verification-request",
        data=json.dumps(request_form_body(event_links=[link], website=link)),
        content_type="application/json",
    )

    assert response.status_code == 422
    errors = {e["field"]: e["message"] for e in response.json()["errors"]}
    assert errors == {"body.website": BAD_LINK, "body.event_links": BAD_LINK}
    assert not OrganizerVerificationRequest.objects.exists()
