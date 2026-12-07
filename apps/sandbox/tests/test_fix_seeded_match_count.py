"""A rerun of ``sandbox_setup`` after the partner submitted a match (#74).

The line "Seeded matches" counts the seeded matches only (external IDs
starting ``sandbox-seed-``), so a rerun prints the same summary however
many matches the partner's integration has submitted since.
"""

from io import StringIO

import pytest
from django.core.management import call_command
from django.test import override_settings

from apps.events.models import Event
from apps.matches.models import Match
from apps.matches.services import record_match
from apps.partners.models import PartnerApplication
from apps.platform_links.models import PlatformPlayerLink
from apps.sandbox import seed

pytestmark = pytest.mark.django_db


def _setup() -> str:
    out = StringIO()
    call_command("sandbox_setup", stdout=out)
    return out.getvalue()


@override_settings(OPEN_SANDBOX=True, DEBUG=True)
def test_a_partner_match_does_not_change_the_seeded_count() -> None:
    first = _setup()
    application = PartnerApplication.objects.get(client_id=seed.SANDBOX_CLIENT_ID)
    seeded = Match.objects.filter(external_id__startswith="sandbox-seed-").count()
    existing = Match.objects.filter(submitted_by_application=application).first()
    assert existing is not None
    players = [
        link.player
        for link in PlatformPlayerLink.objects.filter(
            platform_player_id__in=["sandbox-player-1", "sandbox-player-2"]
        ).select_related("player")
    ]
    record_match(
        submitted_by_application=application,
        event=Event.objects.get(pk=existing.event_id),
        played_on=existing.played_on,
        format=existing.format,
        team_a=[players[0]],
        team_b=[players[1]],
        games=[(11, 3)],
        external_id="partner-own-1",
    )

    again = _setup()

    assert f"Seeded matches: {seeded}" in first
    assert again.splitlines()[1:] == first.splitlines()[1:]
