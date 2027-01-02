"""Made-up operations histories in tests, and what they leave behind.

A test rolls its rows back, but Postgres keeps them on disk as dead rows until
a vacuum, and the test database has no autovacuum (#780). The history of the
whole registry is about a million rows. The first read after a few of them
walks over all the dead ones, and on a slow machine it then took more than the
2 seconds of a check, in a test that had seeded nothing (#808).

So a test in ``apps/devdata/tests`` seeds ``few_metrics()``. One that needs
the whole registry, there or anywhere else, has the marker
``operations_history``. The root ``conftest.py`` empties the tables after both.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace

from django.db import connection

from apps.operations import registry
from apps.operations.models import DailySample, Sample
from apps.operations.tests.registering import restored_registry


@contextmanager
def few_metrics() -> Iterator[None]:
    """Leave one metric of each kind in the registry, the one with the fewest
    labels: about 1 in 14 of the rows."""
    fewest: dict[tuple[object, ...], registry.Metric] = {}
    for metric in registry.metrics():
        kind = (metric.cadence, metric.finished, metric.ranking, metric.unit)
        if kind not in fewest or len(metric.labels) < len(fewest[kind].labels):
            fewest[kind] = metric
    kept = {metric.name for metric in fewest.values()}
    found = registry.collectors()
    with restored_registry(empty=True):
        for one in found:
            if metrics := tuple(m for m in one.metrics if m.name in kept):
                registry._collectors.append(replace(one, metrics=metrics))
        yield


def empty_the_tables() -> None:
    """Take the dead rows off the disk. Only after the test's own transaction."""
    tables = ", ".join(
        connection.ops.quote_name(model._meta.db_table)
        for model in (Sample, DailySample)
    )
    with connection.cursor() as cursor:
        cursor.execute(f"TRUNCATE {tables}")
