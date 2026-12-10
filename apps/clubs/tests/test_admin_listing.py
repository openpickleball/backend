"""The Organizer admin shows ``listed`` read-only (#539, ADR 0124).

Only an admin member's opt-in (``set_listing``) and Account deletion
change it, so a staff edit or a stale form never lists an Organizer.
Made-up data only.
"""

from typing import TYPE_CHECKING

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.clubs.admin import OrganizerAdmin
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import OrganizerFactory

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db


@pytest.fixture
def superuser_client(client: Client) -> Client:
    account: _User = UserFactory.create(is_staff=True, is_superuser=True)
    client.force_login(account)
    return client


def test_listed_is_read_only_in_the_admin() -> None:
    assert "listed" in OrganizerAdmin.readonly_fields


def test_the_change_page_shows_listed_and_a_post_cannot_set_it(
    superuser_client: Client,
) -> None:
    organizer: Organizer = OrganizerFactory.create(name="Made-up Events")
    url = reverse("admin:clubs_organizer_change", args=[organizer.pk])

    page = superuser_client.get(url)
    assert page.status_code == 200
    assert "Listed" in page.content.decode()
    assert 'name="listed"' not in page.content.decode()

    superuser_client.post(
        url,
        {
            "name": "Made-up Events",
            "listed": "on",
            "members-TOTAL_FORMS": "0",
            "members-INITIAL_FORMS": "0",
        },
    )

    assert Organizer.objects.get(pk=organizer.pk).listed is False
