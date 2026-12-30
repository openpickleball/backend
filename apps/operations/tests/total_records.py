"""The stored totals of an OPEN without any record (#815)."""

from datetime import datetime, timedelta

from apps.operations.collectors import (
    PLAYERS_TOTAL,
    PROVISIONAL_RATINGS,
    SETTLED_RATINGS,
    TASKS_ENDED,
    TOTALS,
)
from apps.operations.models import DailySample, Sample
from apps.operations.registry import floor


def store_empty_totals(now: datetime) -> None:
    """Zero for every total, and an hour in which the worker ran nothing."""
    zeros = dict.fromkeys(("minimum", "average", "maximum", "last", "total"), 0)
    for metric in (*TOTALS, PLAYERS_TOTAL, PROVISIONAL_RATINGS, SETTLED_RATINGS):
        at = floor(now, metric.cadence.value)
        for label in metric.labels:
            if metric.cadence.daily:
                DailySample.objects.create(
                    metric=metric.name, label=label, day=at.date(), samples=1, **zeros
                )
            else:
                Sample.objects.create(metric=metric.name, label=label, at=at, value=0)
    hour = floor(now, timedelta(hours=1)) - timedelta(hours=1)
    for label in TASKS_ENDED.labels:
        Sample.objects.create(metric=TASKS_ENDED.name, label=label, at=hour, value=0)
