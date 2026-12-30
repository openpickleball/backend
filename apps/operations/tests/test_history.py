"""A seeded history leaves nothing behind for the next test (#808).

Each test here stands alone: none looks at what another one left.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from django.db import connection, transaction

from apps.operations import registry
from apps.operations.models import DailySample, Sample
from apps.operations.tests.history import empty_the_tables, few_metrics

NOW = datetime(2026, 12, 30, 12, tzinfo=UTC)


def _kinds() -> set[tuple[object, ...]]:
    return {(m.cadence, m.finished, m.ranking, m.unit) for m in registry.metrics()}


def test_the_few_metrics_are_one_of_each_kind() -> None:
    before = registry.metrics()
    kinds = _kinds()

    with few_metrics():
        assert _kinds() == kinds
        assert len(registry.metrics()) == len(kinds)

    assert registry.metrics() == before


def _sizes() -> tuple[int, int]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_relation_size('operations_sample'),"
            " pg_relation_size('operations_dailysample')"
        )
        samples, days = cursor.fetchone()
    return samples, days


@pytest.mark.django_db
def test_emptying_the_tables_takes_rolled_back_rows_off_the_disk() -> None:
    with transaction.atomic():
        Sample.objects.create(metric="emails_waiting", at=NOW, value=1)
        DailySample.objects.create(
            metric="emails_waiting",
            day=NOW.date(),
            minimum=1,
            average=1,
            maximum=1,
            last=1,
            samples=1,
        )
        transaction.set_rollback(True)
    assert not Sample.objects.exists()
    assert not DailySample.objects.exists()
    assert min(_sizes()) > 0

    empty_the_tables()

    assert _sizes() == (0, 0)


# The hook in the root conftest.py, called with a made-up test


@pytest.fixture
def root_conftest(pytestconfig: pytest.Config) -> Any:
    found = pytestconfig.pluginmanager.get_plugin(
        str(pytestconfig.rootpath / "conftest.py")
    )
    assert found is not None
    return found


@pytest.mark.parametrize(
    ("marker", "test_database", "expected"),
    [
        ("operations_history", True, ["unblocked", "emptied", "blocked"]),
        ("django_db", True, []),
        # The connection may be to the developer's own database.
        ("operations_history", False, []),
    ],
    ids=["marked", "not marked", "no test database"],
)
def test_the_hook_empties_the_tables_after_a_marked_test(
    root_conftest: Any,
    monkeypatch: pytest.MonkeyPatch,
    marker: str,
    test_database: bool,
    expected: list[str],
) -> None:
    done: list[str] = []

    @contextmanager
    def unblock() -> Iterator[None]:
        done.append("unblocked")
        yield
        done.append("blocked")

    monkeypatch.setattr(
        root_conftest, "empty_the_tables", lambda: done.append("emptied")
    )
    stash = pytest.Stash()
    if test_database:
        stash[root_conftest._TEST_DATABASE] = SimpleNamespace(unblock=unblock)
    item = SimpleNamespace(
        config=SimpleNamespace(stash=stash),
        get_closest_marker=lambda name: name if name == marker else None,
    )

    teardown = root_conftest.pytest_runtest_teardown(item)
    next(teardown)
    # The test's own teardown, with its rollback, runs here.
    assert done == []
    assert next(teardown, "ended") == "ended"

    assert done == expected


@pytest.mark.django_db
def test_the_hook_knows_the_test_database(
    root_conftest: Any, pytestconfig: pytest.Config
) -> None:
    assert root_conftest._TEST_DATABASE in pytestconfig.stash
