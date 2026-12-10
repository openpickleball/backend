"""``Organizer.listed``: the public listing consent (#539, ADR 0124)."""

import pytest

from apps.clubs.models import Organizer, listed_organizers
from apps.clubs.tests.factories import OrganizerFactory, verified_organizer

pytestmark = pytest.mark.django_db


def test_a_new_organizer_is_not_listed() -> None:
    organizer = Organizer.objects.create(name="Made-up Events")

    assert Organizer.objects.get(pk=organizer.pk).listed is False


def test_a_stale_full_save_never_writes_listed_back() -> None:
    organizer: Organizer = OrganizerFactory.create()
    Organizer.objects.filter(pk=organizer.pk).update(listed=True)
    stale = Organizer.objects.get(pk=organizer.pk)
    Organizer.objects.filter(pk=organizer.pk).update(listed=False)

    stale.name = "Made-up Renamed Events"
    stale.save()

    stored = Organizer.objects.get(pk=organizer.pk)
    assert stored.name == "Made-up Renamed Events"
    assert stored.listed is False


def test_listed_organizers_holds_only_listed_verified_ones_in_name_order() -> None:
    second = verified_organizer(name="beta Made-up Events")
    first = verified_organizer(name="Alpha Made-up Events")
    unlisted = verified_organizer(name="Aardvark Made-up Events")
    unverified: Organizer = OrganizerFactory.create(name="Aaa Made-up Events")
    Organizer.objects.filter(pk__in=[first.pk, second.pk, unverified.pk]).update(
        listed=True
    )

    listed = list(listed_organizers())

    assert listed == [first, second]
    assert unlisted not in listed
