"""The stored release of the community charts (#722, ADR 0153). Made-up
data only."""

from datetime import date

import pytest
from django.db import IntegrityError, transaction

from apps.insights.models import CommunityRelease, ReleaseCadence

HIDDEN = "Made-up hidden group"


def _release(cadence: str) -> CommunityRelease:
    return CommunityRelease.objects.create(
        cadence=cadence, released_on=date(2026, 6, 29), methods_version="1", charts=[]
    )


@pytest.mark.django_db
def test_there_is_one_row_per_cadence() -> None:
    _release(ReleaseCadence.WEEKLY)
    _release(ReleaseCadence.MONTHLY)
    _release(ReleaseCadence.PREDICTIONS)

    with pytest.raises(IntegrityError), transaction.atomic():
        _release(ReleaseCadence.WEEKLY)


@pytest.mark.django_db
def test_the_database_refuses_another_cadence() -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        _release("daily")


def test_cs22_its_text_names_no_group() -> None:
    release = CommunityRelease(
        cadence=ReleaseCadence.WEEKLY,
        released_on=date(2026, 6, 29),
        methods_version="1",
        charts=[],
        large_enough={"players_by_state": [HIDDEN]},
    )

    assert str(release) == "weekly"
    assert HIDDEN not in repr(release)
