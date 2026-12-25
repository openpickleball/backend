"""Reading a request whose website the client refuses logs nothing (#470).

``website_host`` is a pure parse on the API read path, which sends
nothing, so it must not log the outbound client's "Outbound request
refused" warning on every read. Made-up data only.
"""

import logging
from collections.abc import Iterator

import pytest
from allauth.account.models import EmailAddress
from django.core.cache import cache
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.clubs.models import MemberRole
from apps.clubs.tests.factories import OrganizerMemberFactory, verification_request
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def test_an_ip_website_reads_with_no_refusal_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    request = verification_request(website="https://192.0.2.10/")
    admin: User = UserFactory.create()
    EmailAddress.objects.create(
        user=admin, email=admin.email, verified=True, primary=True
    )
    enroll_totp(admin)
    PlayerFactory.create(account=admin)
    OrganizerMemberFactory.create(
        organizer=request.organizer, account=admin, role=MemberRole.ADMIN
    )
    client = Client()
    client.force_login(admin)

    with caplog.at_level(logging.DEBUG):
        response = client.get(
            f"/api/v1/organizer/organizers/{request.organizer.public_code}"
            "/verification-request"
        )

    assert response.status_code == 200
    assert response.json()["has_website"] is True
    assert response.json()["website_host"] is None
    assert not [
        record
        for record in caplog.records
        if "Outbound request refused" in record.getMessage()
    ]
