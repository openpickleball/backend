"""Player.save() checks the encrypted text fields' type and length
(issue #115, ADR 0046).

Their columns are text now, so the database no longer limits a first or
last name to 64 characters or a gender division to 8. save() refuses a
value that is not text or is too long, with a fixed message that never
holds the value.
"""

import pytest
from django.core.exceptions import ValidationError

from apps.accounts.tests.factories import UserFactory
from apps.players.models import Player

pytestmark = pytest.mark.django_db

MARKER = "zqxjmarker"


def _new(**values: object) -> Player:
    fields: dict[str, object] = {
        "display_name": "Made-up Player",
        "birth_year": 1990,
        "birth_month": 6,
        "gender_division": "mens",
        **values,
    }
    return Player(account=UserFactory.create(), **fields)


def _text(error: ValidationError) -> str:
    return " ".join(m for ms in error.message_dict.values() for m in ms)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("first_name", MARKER * 7),
        ("first_name", "x" * 500),
        ("first_name", 5),
        ("last_name", b"bytes"),
        ("last_name", MARKER * 7),
        ("gender_division", 7),
    ],
)
def test_save_refuses_a_long_or_non_text_value(field: str, value: object) -> None:
    player = _new(**{field: value})

    with pytest.raises(ValidationError) as caught:
        player.save()

    assert set(caught.value.message_dict) == {field}
    assert MARKER not in _text(caught.value)
    assert not Player.objects.exists()


def test_an_update_fields_save_naming_last_name_refuses_a_long_one() -> None:
    player = _new(first_name="Made", last_name="Up")
    player.save()
    player.last_name = "x" * 65

    with pytest.raises(ValidationError) as caught:
        player.save(update_fields=["last_name"])

    assert set(caught.value.message_dict) == {"last_name"}
    player.refresh_from_db()
    assert player.last_name == "Up"


def test_a_last_name_at_the_limit_saves() -> None:
    player = _new(first_name="Made", last_name="x" * 64)

    player.save()

    player.refresh_from_db()
    assert player.last_name == "x" * 64
