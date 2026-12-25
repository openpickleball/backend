"""A new Organizer never starts on the public listing (#539, ADR 0124).

Listing needs an admin's consent through ``apps.clubs.self_service``, so
``save()`` refuses to insert an Organizer with ``listed`` on, as it
refuses one that carries verification. Made-up data only.
"""

import pytest

from apps.clubs.models import Organizer
from apps.clubs.tests.factories import OrganizerFactory
from apps.public_ids.models import IssuedCode

pytestmark = pytest.mark.django_db


def test_create_refuses_a_listed_organizer() -> None:
    issued = IssuedCode.objects.count()

    with pytest.raises(ValueError, match=r"apps\.clubs\.self_service"):
        Organizer.objects.create(name="Made-up Events", listed=True)

    assert not Organizer.objects.exists()
    assert IssuedCode.objects.count() == issued


def test_the_copy_recipe_refuses_a_listed_organizer() -> None:
    original: Organizer = OrganizerFactory.create(name="Made-up Events")
    Organizer.objects.filter(pk=original.pk).update(listed=True)
    copy = Organizer.objects.get(pk=original.pk)
    copy.public_code = None  # type: ignore[assignment]
    copy.pk = None
    copy._state.adding = True

    with pytest.raises(ValueError, match=r"apps\.clubs\.self_service"):
        copy.save()

    assert Organizer.objects.count() == 1
