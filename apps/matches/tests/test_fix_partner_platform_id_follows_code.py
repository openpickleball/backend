"""A partner response shows a player's platform player ID only when it
also shows the player's OPEN Code (#32 review). A player under 13 (one
who gave a wrong birth year) kept a platform ID while the code was
hidden. Made-up data only.
"""

import secrets
from datetime import date, timedelta

import pytest
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.platform_links import services as links
from apps.players.age import age_limit_date
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

MATCHES = "/api/v1/partner/matches"
PLATFORM_ID = "made-up-platform-under-13"


def test_a_player_under_13_shows_neither_code_nor_platform_id() -> None:
    organizer = verified_organizer()
    application = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )
    member = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    event = EventFactory.create(organizer=organizer)
    child = PlayerFactory.create()
    opponent = PlayerFactory.create()
    links.create_link(
        member,
        organizer.pk,
        client_id=application.client_id,
        platform_player_id=PLATFORM_ID,
        player_code=child.public_code,
    )
    links.confirm_link(
        member,
        organizer.pk,
        client_id=application.client_id,
        player_code=child.public_code,
        platform_player_id=PLATFORM_ID,
    )
    # A wrong birth year found later: the player is 12. A raw write, since
    # Player.save() refuses an age under 13.
    Player.objects.filter(pk=child.pk).update(
        birth_year=age_limit_date().year - 12, birth_month=1
    )
    raw = secrets.token_urlsafe(32)
    token = get_access_token_model()(
        application=application,
        scope="matches:read matches:write",
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    headers = {"Authorization": f"Bearer {raw}"}

    posted = Client().post(
        MATCHES,
        {
            "external_id": "made-up-under-13",
            "event": event.public_code,
            "played_on": date(2026, 6, 1).isoformat(),
            "format": "singles",
            "team_a": [{"platform_player_id": PLATFORM_ID}],
            "team_b": [{"code": opponent.public_code}],
            "games": [{"team_a": 11, "team_b": 7}],
        },
        content_type="application/json",
        headers=headers,
    )
    read = Client().get(f"{MATCHES}/{posted.json()['code']}", headers=headers)

    assert posted.status_code == 201
    hidden = [{"code": None, "platform_player_id": None}]
    assert posted.json()["team_a"] == hidden
    assert read.json()["team_a"] == hidden
    assert PLATFORM_ID not in posted.content.decode()
    assert PLATFORM_ID not in read.content.decode()
