"""The stored samples and daily rows (#804, ADR 0165).

Each row is a metric's name, at most one label, a time, and numbers. The
models refuse a series outside the registry (OD2), and the database
refuses a name or label that is not shaped like one, so neither table can
hold an email address or typed text. The tables have no foreign key
(OD11) and no admin. Write them only through ``apps.operations.services``.
"""

from collections.abc import Iterable
from typing import Any, ClassVar, Self

from django.db import models
from django.db.models import Q

from apps.operations.registry import (
    LABEL_MAX_LENGTH,
    LABEL_PATTERN,
    NAME_MAX_LENGTH,
    NAME_PATTERN,
    check_series,
)


class SeriesQuerySet[T: "SeriesRow"](models.QuerySet[T]):
    def bulk_create(self, objs: Iterable[T], *args: Any, **kwargs: Any) -> list[T]:
        rows = list(objs)
        for row in rows:
            check_series(row.metric, row.label)
        return super().bulk_create(rows, *args, **kwargs)


class SeriesRow(models.Model):
    """What both tables share: the series, and the check of it."""

    metric = models.CharField(max_length=NAME_MAX_LENGTH)
    label = models.CharField(max_length=LABEL_MAX_LENGTH, blank=True, default="")

    objects: ClassVar[models.Manager[Self]] = SeriesQuerySet.as_manager()

    class Meta:
        abstract = True
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(metric__regex=NAME_PATTERN),
                name="%(app_label)s_%(class)s_metric_shape",
            ),
            models.CheckConstraint(
                condition=Q(label__regex=LABEL_PATTERN),
                name="%(app_label)s_%(class)s_label_shape",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.metric} {self.label}".strip()

    def save(self, *args: Any, **kwargs: Any) -> None:
        check_series(self.metric, self.label)
        super().save(*args, **kwargs)


class Sample(SeriesRow):
    """One number at one time, kept for 30 days (OD13)."""

    # Rounded down to the metric's cadence (OD16).
    at = models.DateTimeField(db_index=True)
    value = models.FloatField()

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            *SeriesRow.Meta.constraints,
            models.UniqueConstraint(
                fields=["metric", "label", "at"], name="operations_sample_one_each"
            ),
        ]

    def __str__(self) -> str:
        return f"{super().__str__()} {self.at.isoformat()}"


class DailySample(SeriesRow):
    """One finished UTC day of one series, kept for 397 days (OD13)."""

    day = models.DateField(db_index=True)
    minimum = models.FloatField()
    average = models.FloatField()
    maximum = models.FloatField()
    last = models.FloatField()
    # Only for a metric whose samples add up (Combine.TOTAL).
    total = models.FloatField(null=True, blank=True)
    # How many samples the day holds, to mark a partly sampled one (OD24).
    samples = models.PositiveIntegerField()

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            *SeriesRow.Meta.constraints,
            models.UniqueConstraint(
                fields=["metric", "label", "day"], name="operations_daily_one_each"
            ),
        ]

    def __str__(self) -> str:
        return f"{super().__str__()} {self.day.isoformat()}"
