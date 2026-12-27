"""The limits of the Operations dashboard are in one module (#806)."""

import subprocess
import sys
from datetime import timedelta
from typing import Any

from django.conf import settings as django_settings

from apps.operations import thresholds


def test_od25_samples_are_late_when_the_heartbeat_is() -> None:
    assert timedelta(minutes=15) == thresholds.HEARTBEAT_LATE_AFTER
    assert thresholds.SAMPLES_LATE_AFTER == thresholds.HEARTBEAT_LATE_AFTER


def test_the_email_limit_is_the_status_apis(settings: Any) -> None:
    settings.OPEN_EMAIL_DELAY_THRESHOLD_SECONDS = 1860

    assert thresholds.email_delay() == timedelta(minutes=31)


def test_a_queue_is_a_warning_before_it_is_a_problem() -> None:
    assert (thresholds.QUEUE_WARNING, thresholds.QUEUE_PROBLEM) == (100, 1000)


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
