"""``seed_dev_data`` gives every Organizer a Club that granted it, even
with fewer Clubs than Organizers (#372 review), so each one's request
meets basic evidence and it is verified. Made-up data only."""

import pytest
from pytest_django.fixtures import Settings

from apps.clubs.models import ClubOrganizerGrant, Organizer
from apps.devdata import seed

pytestmark = [pytest.mark.django_db, pytest.mark.match_age_limit]


def test_fewer_clubs_than_organizers_still_verifies_every_one(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.DEBUG = True
    monkeypatch.setattr(seed, "ORGANIZERS", 3)
    monkeypatch.setattr(seed, "CLUBS", 1)

    seed.seed(players=8, password="made-up-test-password")

    assert Organizer.objects.count() == 3
    assert not Organizer.objects.filter(verified_at__isnull=True).exists()
    for organizer in Organizer.objects.all():
        assert ClubOrganizerGrant.objects.filter(organizer=organizer).exists()
