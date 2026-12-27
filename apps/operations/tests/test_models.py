"""What the sample tables refuse (#804, ADR 0165: OD1, OD2, OD16)."""

from datetime import UTC, date, datetime
from typing import Any

import pytest
from django.contrib import admin
from django.db import IntegrityError, connection, transaction

from apps.operations.models import DailySample, Sample
from apps.operations.registry import UnknownSeries
from apps.operations.tests.registering import make_metric, register

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("empty_registry")]

AT = datetime(2026, 12, 27, 12, tzinfo=UTC)
DAY = date(2026, 12, 27)
EMAIL = "player@example.com"


def _sample(metric: str, label: str = "") -> Sample:
    return Sample(metric=metric, label=label, at=AT, value=1)


def _daily(metric: str, label: str = "") -> DailySample:
    return DailySample(
        metric=metric,
        label=label,
        day=DAY,
        minimum=1,
        average=1,
        maximum=1,
        last=1,
        samples=1,
    )


@pytest.mark.parametrize("make", [_sample, _daily])
@pytest.mark.parametrize(
    ("metric", "label"), [("other", ""), (EMAIL, ""), ("made_up", EMAIL)]
)
def test_od2_the_models_refuse_a_series_outside_the_registry(
    make: Any, metric: str, label: str
) -> None:
    register(make_metric())
    row = make(metric, label)
    model = type(row)

    with pytest.raises(UnknownSeries):
        row.save()
    with pytest.raises(UnknownSeries):
        model.objects.bulk_create([make("made_up"), row])
    with pytest.raises(UnknownSeries):
        model.objects.bulk_create(iter([row]), ignore_conflicts=True)
    values = {
        field.name: getattr(row, field.name)
        for field in model._meta.fields
        if field.name != "id"
    }
    with pytest.raises(UnknownSeries):
        model.objects.create(**values)
    assert model.objects.count() == 0


@pytest.mark.parametrize("make", [_sample, _daily])
def test_a_registered_series_is_stored(make: Any) -> None:
    register(make_metric(labels=("a", "b")))
    model = type(make("made_up", "a"))

    make("made_up", "a").save()
    model.objects.bulk_create(iter([make("made_up", "b")]))

    assert model.objects.count() == 2


@pytest.mark.parametrize(
    ("metric", "label"),
    [
        (EMAIL, ""),
        ("with space", ""),
        ("", ""),
        ("made_up\n", ""),
        ("made_up", EMAIL),
        ("made_up", "with space"),
        ("made_up", "a\n"),
    ],
)
@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO operations_sample (metric, label, at, value)"
        " VALUES (%s, %s, '2026-12-27T12:00Z', 1)",
        "INSERT INTO operations_dailysample"
        " (metric, label, day, minimum, average, maximum, last, samples)"
        " VALUES (%s, %s, '2026-12-27', 1, 1, 1, 1, 1)",
    ],
    ids=["sample", "daily"],
)
def test_od1_the_database_refuses_text_that_is_not_a_name(
    sql: str, metric: str, label: str
) -> None:
    with (
        pytest.raises(IntegrityError),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(sql, [metric, label])


@pytest.mark.parametrize("make", [_sample, _daily])
def test_od16_the_database_keeps_one_row_for_a_series_and_time(make: Any) -> None:
    register(make_metric())
    make("made_up").save()

    with pytest.raises(IntegrityError), transaction.atomic():
        make("made_up").save()


@pytest.mark.parametrize("model", [Sample, DailySample])
def test_od11_the_tables_stand_alone(model: Any) -> None:
    assert not any(field.is_relation for field in model._meta.get_fields())
    assert not admin.site.is_registered(model)


def test_a_row_names_its_series_and_time() -> None:
    assert str(_sample("made_up", "a")) == "made_up a 2026-12-27T12:00:00+00:00"
    assert str(_daily("made_up")) == "made_up 2026-12-27"
