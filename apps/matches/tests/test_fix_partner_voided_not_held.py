"""A voided match is never held in a partner read (#32 review), as in the
first-party reads: an open possible duplicate flag that still links it
to a live match holds nothing once it is voided. Made-up data only.
"""

import secrets
from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.events.tests.factories import EventFactory
from apps.matches.models import FlagReason, MatchFlag, MatchStatus
from apps.matches.tests.factories import MatchFactory, void_for_test
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)

pytestmark = pytest.mark.django_db

MATCHES = "/api/v1/partner/matches"


def _token(application: PartnerApplication) -> str:
    raw = secrets.token_urlsafe(32)
    token = get_access_token_model()(
        application=application,
        scope="matches:read",
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw


def test_a_voided_match_is_not_held_and_is_listed_as_unheld() -> None:
    application = approved_application()
    event = EventFactory.create()
    OrganizerApplicationGrantFactory.create(
        organizer=event.organizer, application=application
    )
    own = MatchFactory.create(
        by_application=True,
        submitted_by_application=application,
        event=event,
    )
    other = MatchFactory.create()
    MatchFlag.objects.create(
        match=other, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=own
    )
    void_for_test(own)
    headers = {"Authorization": f"Bearer {_token(application)}"}

    one = Client().get(f"{MATCHES}/{own.public_code}", headers=headers).json()
    held = Client().get(MATCHES, {"held": "true"}, headers=headers).json()
    unheld = Client().get(MATCHES, {"held": "false"}, headers=headers).json()

    assert one["status"] == MatchStatus.VOIDED
    assert one["held"] is False
    assert held["count"] == 0
    assert [item["code"] for item in unheld["items"]] == [own.public_code]
