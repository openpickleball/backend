"""The stored samples, daily rows, and release markers (#804, #817, ADR 0165).

A sample or a daily row is a metric's name, at most one label, a time, and numbers. The
models refuse a series outside the registry (OD2), and the database
refuses a name or label that is not shaped like one, so neither table can
hold an email address or typed text. A release marker holds a commit or a
version, and both refuse any other text (OD12). The tables have no foreign key
(OD11) and no admin. Write samples and daily rows only through
``apps.operations.services``, and release markers only through
``apps.operations.releases``.
"""

import re
from collections.abc import Iterable
from typing import Any, ClassVar, Final, Self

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


RELEASE_MAX_LENGTH: Final = 40
# A commit hash, or a version of two or three numbers. Four would let an IP
# address in (OD3).
RELEASE_PATTERN: Final = r"^([0-9a-f]{7,40}|v?[0-9]+(\.[0-9]+){1,2}((a|b|rc)[0-9]+)?)$"


class BadRelease(ValueError):
    """A release that is neither a commit hash nor a version number."""


def is_release(value: str) -> bool:
    """Whether ``value`` is shaped like a commit hash or a version."""
    # fullmatch, because ``$`` alone lets a line break at the end through.
    return (
        len(value) <= RELEASE_MAX_LENGTH
        and re.fullmatch(RELEASE_PATTERN, value) is not None
    )


def _check_release(value: str) -> None:
    if not is_release(value):
        raise BadRelease("a release must be a commit hash or a version number")


class ReleaseKind(models.TextChoices):
    """The process that reports the release it runs."""

    WEB = "web", "Web"
    WORKER = "worker", "Worker"


class ReleaseMarkerQuerySet[ModelT: "ReleaseMarker" = "ReleaseMarker", RowT = ModelT](
    models.QuerySet[ModelT, RowT]
):
    def bulk_create(
        self, objs: Iterable[ModelT], *args: Any, **kwargs: Any
    ) -> list[ModelT]:
        rows = list(objs)
        for row in rows:
            _check_release(row.value)
        return super().bulk_create(rows, *args, **kwargs)


class ReleaseMarker(models.Model):
    """A change of the running release, kept for 397 days (OD12, OD13).

    ``at`` is when a process with this release first reported it. Write it
    only through ``apps.operations.releases``.
    """

    kind = models.CharField(max_length=10, choices=ReleaseKind.choices)
    value = models.CharField(max_length=RELEASE_MAX_LENGTH)
    at = models.DateTimeField()

    objects: ClassVar[models.Manager[Self]] = ReleaseMarkerQuerySet.as_manager()

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(kind__in=ReleaseKind.values),
                name="operations_release_kind",
            ),
            models.CheckConstraint(
                condition=Q(value__regex=RELEASE_PATTERN),
                name="operations_release_value_shape",
            ),
            models.UniqueConstraint(
                fields=["kind", "at"], name="operations_release_one_each"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind} {self.value} {self.at.isoformat()}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        _check_release(self.value)
        super().save(*args, **kwargs)
