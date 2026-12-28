"""An Event never names a closed Organizer (#889). Made-up data only."""

import pytest
from django.core.exceptions import ValidationError

from apps.clubs.models import CLOSED_ORGANIZER_MESSAGE
from apps.clubs.tests.factories import closed_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory

pytestmark = pytest.mark.django_db


def test_a_new_event_cannot_name_a_closed_organizer() -> None:
    event = EventFactory.build(organizer=closed_organizer())

    for refused in (event.clean, event.save):
        with pytest.raises(ValidationError) as caught:
            refused()
        assert caught.value.message_dict == {"organizer": [CLOSED_ORGANIZER_MESSAGE]}

    assert not Event.objects.exists()


@pytest.mark.parametrize("update_fields", [None, ["organizer"], ["organizer_id"]])
def test_an_event_cannot_move_to_a_closed_organizer(
    update_fields: list[str] | None,
) -> None:
    event = EventFactory.create()
    before = event.organizer_id
    event.organizer = closed_organizer()

    with pytest.raises(ValidationError) as caught:
        event.save(update_fields=update_fields)

    assert caught.value.message_dict == {"organizer": [CLOSED_ORGANIZER_MESSAGE]}
    event.refresh_from_db()
    assert event.organizer_id == before


def test_a_save_that_does_not_write_the_organizer_is_not_refused() -> None:
    event = EventFactory.create()
    event.organizer = closed_organizer()
    event.name = "Made-up New Name"

    event.save(update_fields=["name"])

    event.refresh_from_db()
    assert event.name == "Made-up New Name"
