"""The limits of the Operations dashboard are in one module (#806)."""

import subprocess
import sys
from datetime import timedelta
from itertools import pairwise
from typing import Any

from django.conf import settings as django_settings

from apps.operations import thresholds
from config.status_page_alert import CACHE_SECONDS, LATE_AFTER


def test_od25_samples_are_late_when_the_heartbeat_is() -> None:
    assert timedelta(minutes=15) == thresholds.HEARTBEAT_LATE_AFTER
    assert thresholds.SAMPLES_LATE_AFTER == thresholds.HEARTBEAT_LATE_AFTER


def test_the_email_limit_is_the_status_apis(settings: Any) -> None:
    settings.OPEN_EMAIL_DELAY_THRESHOLD_SECONDS = 1860

    assert thresholds.email_delay() == timedelta(minutes=31)


def test_a_queue_is_a_warning_before_it_is_a_problem() -> None:
    assert (thresholds.QUEUE_WARNING, thresholds.QUEUE_PROBLEM) == (100, 1000)


def test_the_status_check_limit_allows_two_runs_of_its_task() -> None:
    """The task renews the time it keeps, so the page sees it at most that
    much older. The cache must still hold it when the limit passes."""
    schedule = django_settings.CELERY_BEAT_SCHEDULE["check-status-page-runs"]
    entry: Any = schedule["schedule"]
    # Each hour and day, so the gaps of one hour are all of them.
    assert (len(entry.hour), len(entry.day_of_week)) == (24, 7)
    minutes = sorted(entry.minute)
    gaps = [later - earlier for earlier, later in pairwise([*minutes, minutes[0] + 60])]
    two_runs = timedelta(minutes=2 * max(gaps))

    assert thresholds.status_check_delay() == LATE_AFTER + two_runs
    assert thresholds.status_check_delay() < timedelta(seconds=CACHE_SECONDS)


def test_the_shares_are_those_of_the_alerts() -> None:
    """docs/runbook.md, "Alerts": the alerts of both clusters are at 80%."""
    assert (thresholds.FULL_WARNING, thresholds.FULL_PROBLEM) == (80, 90)
    # The longest task may run 30 minutes.
    assert timedelta(hours=1) == thresholds.TRANSACTION_WARNING


def test_the_sizes_of_the_data_stores(settings: Any) -> None:
    settings.OPERATIONS_POSTGRES_DISK_GIB = 10
    settings.OPERATIONS_VALKEY_MEMORY_GIB = 1
    assert thresholds.postgres_disk_bytes() == 10_737_418_240
    assert thresholds.valkey_memory_bytes() == 1_073_741_824

    settings.OPERATIONS_POSTGRES_DISK_GIB = None
    settings.OPERATIONS_VALKEY_MEMORY_GIB = None
    assert thresholds.postgres_disk_bytes() is None
    assert thresholds.valkey_memory_bytes() is None


def test_it_loads_without_the_app_registry() -> None:
    """``config.operations`` and any process may import it."""
    result = subprocess.run(
        [sys.executable, "-c", "import apps.operations.thresholds"],
        cwd=django_settings.BASE_DIR,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
