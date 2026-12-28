"""Creating an Event for an Organizer deleted after the Event was checked
is the documented 409, never a claim that the Organizer is closed (#889
review). Made-up data only.
"""

from typing import Any

import pytest
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import MemberRole, Organizer
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.models import Event

pytestmark = pytest.mark.django_db


def test_an_organizer_deleted_between_the_check_and_the_save_is_a_409(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organizer = verified_organizer()
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )
    full_clean = Event.full_clean

    def clean_then_delete(event: Event, *args: Any, **kwargs: Any) -> None:
        full_clean(event, *args, **kwargs)
        # A verification request protects its Organizer.
        organizer.verification_requests.all().delete()
        Organizer.objects.filter(pk=organizer.pk).delete()

    monkeypatch.setattr(Event, "full_clean", clean_then_delete)
    client = Client()
    client.force_login(account)

    response = client.post(
        "/api/v1/organizer/events",
        {
            "organizer": organizer.public_code,
            "name": "Made-up Race Cup",
            "kind": "league",
            "start_date": "2026-03-01",
            "end_date": "2099-03-02",
        },
        content_type="application/json",
    )

    assert response.status_code == 409, response.content
    assert response.json() == {
        "code": "event_not_saved",
        "message": "The event could not be saved. Try again.",
        "errors": [],
    }
    assert not Event.objects.exists()
