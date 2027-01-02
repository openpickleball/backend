"""A process compared its release once and never again, so a wrong newest
marker stayed (#817). Made-up data only."""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.operations import releases
from apps.operations.models import ReleaseKind, ReleaseMarker
from apps.operations.releases import report_release

pytestmark = pytest.mark.django_db

A = "a1" * 20
B = "b2" * 20
KINDS = pytest.mark.parametrize("kind", ReleaseKind)


def _forget() -> None:
    """Empty what this process remembers, whatever it is called."""
    for name, value in vars(releases).items():
        private = name.startswith("_") and not name.startswith("__")
        if private and isinstance(value, dict | set):
            value.clear()


@pytest.fixture
def clock(settings: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    """The clock of one process, which runs release A and has reported it."""
    now = [1000.0]
    monkeypatch.setattr(releases, "_monotonic", lambda: now[0])
    settings.SENTRY_RELEASE = A
    _forget()
    yield now
    _forget()


def _values(kind: ReleaseKind) -> list[str]:
    rows = ReleaseMarker.objects.filter(kind=kind).order_by("at")
    return list(rows.values_list("value", flat=True))


@KINDS
def test_an_abandoned_deploy_corrects_itself(
    clock: list[float], kind: ReleaseKind
) -> None:
    """B reported and was then stopped, while A went on."""
    report_release(kind)
    now = timezone.now()
    ReleaseMarker.objects.update(at=now - timedelta(minutes=30))
    ReleaseMarker.objects.create(kind=kind, value=B, at=now - timedelta(minutes=16))

    clock[0] += 5 * 60
    report_release(kind)

    assert _values(kind) == [A, B, A]


@KINDS
def test_a_table_emptied_under_a_live_process_gets_its_release_again(
    clock: list[float], kind: ReleaseKind
) -> None:
    report_release(kind)
    ReleaseMarker.objects.all().delete()

    clock[0] += 5 * 60
    report_release(kind)

    assert _values(kind) == [A]
