"""The stored network snapshot and the rule for a published count (#580).

The database itself refuses an exact count: each count is null or a
multiple of 10 that is at least 10, and there is one row only. Made-up
data only.
"""

from typing import Any

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.network.models import COUNT_FIELDS, NetworkSnapshot
from apps.network.services import published_count


@pytest.mark.parametrize(
    ("exact", "published"),
    [
        (0, None),
        (1, None),
        (9, None),
        (10, 10),
        (11, 10),
        (19, 10),
        (20, 20),
        (99, 90),
        (100, 100),
        (12_345, 12_340),
    ],
)
def test_a_count_is_rounded_down_and_hidden_under_the_floor(
    exact: int, published: int | None
) -> None:
    assert published_count(exact) == published


def _snapshot(**values: Any) -> NetworkSnapshot:
    return NetworkSnapshot.objects.create(
        **{"pk": 1, "generated_at": timezone.now(), **values}
    )


@pytest.mark.django_db
def test_every_count_may_be_null_or_a_published_value() -> None:
    _snapshot(**dict.fromkeys(COUNT_FIELDS, None))
    NetworkSnapshot.objects.update(**dict.fromkeys(COUNT_FIELDS, 10))
    NetworkSnapshot.objects.update(**dict.fromkeys(COUNT_FIELDS, 12_340))


@pytest.mark.django_db
@pytest.mark.parametrize("field", COUNT_FIELDS)
@pytest.mark.parametrize("exact", [0, 9, 15])
def test_the_database_refuses_a_count_the_rule_never_publishes(
    field: str, exact: int
) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        _snapshot(**{field: exact})


@pytest.mark.django_db
def test_the_database_refuses_a_second_row() -> None:
    _snapshot()
    with pytest.raises(IntegrityError), transaction.atomic():
        _snapshot(pk=2)


def test_its_text_holds_no_value() -> None:
    assert str(NetworkSnapshot(matches_total=120)) == "Network snapshot"
