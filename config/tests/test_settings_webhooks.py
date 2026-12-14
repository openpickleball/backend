"""The webhook settings (#84, #86, #87).

``WEBHOOK_SECRET_OVERLAP_HOURS`` is whole hours from 0 to 8760 (default
24; 0 ends the old signing secret at rotation), and
``WEBHOOK_ENDPOINTS_PER_APPLICATION`` a whole number from 1 (default 5).
``WEBHOOK_MAX_ATTEMPTS`` is a whole number from 1 to 10 (default 8). The
upper end matters: with more tries the last ones would come after
``WEBHOOK_SEND_WINDOW_HOURS`` and never be sent.
``WEBHOOK_DISABLE_AFTER_FAILED_EVENTS`` is a whole number from 1 to 100
(default 5).
A bad value stops startup, naming the variable, never echoing the value.
"""

import json

import pytest
from django.conf import settings

from config.tests.test_settings import LOCAL_DEBUG, _run

OVERLAP = "WEBHOOK_SECRET_OVERLAP_HOURS"
LIMIT = "WEBHOOK_ENDPOINTS_PER_APPLICATION"
TRIES = "WEBHOOK_MAX_ATTEMPTS"
DISABLE = "WEBHOOK_DISABLE_AFTER_FAILED_EVENTS"
PRINT = f"""
import django
from django.conf import settings
django.setup()
print([
    settings.{OVERLAP}, settings.{LIMIT}, settings.{TRIES}, settings.{DISABLE}
])
"""


def _loaded(env: dict[str, str]) -> list[int]:
    result = _run(["-c", PRINT], {**LOCAL_DEBUG, **env})
    assert result.returncode == 0, result.stderr
    loaded: list[int] = json.loads(result.stdout)
    return loaded


@pytest.mark.parametrize("env", [{}, {OVERLAP: "", LIMIT: " ", TRIES: "", DISABLE: ""}])
def test_unset_or_empty_gives_the_defaults(env: dict[str, str]) -> None:
    assert _loaded(env) == [24, 5, 8, 5]


def test_whole_numbers_are_read() -> None:
    assert _loaded({OVERLAP: "0", LIMIT: "12", TRIES: "1", DISABLE: "1"}) == [
        0,
        12,
        1,
        1,
    ]
    assert _loaded({TRIES: "10", DISABLE: "100"})[2:] == [10, 100]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        (OVERLAP, "8761"),
        (OVERLAP, "one-MARKER"),
        (LIMIT, "0"),
        (LIMIT, "one-MARKER"),
        (TRIES, "0"),
        (TRIES, "11"),
        (TRIES, "one-MARKER"),
        (DISABLE, "0"),
        (DISABLE, "101"),
        (DISABLE, "one-MARKER"),
    ],
)
def test_a_bad_value_stops_startup_without_echoing_it(name: str, value: str) -> None:
    result = _run(["manage.py", "check"], {**LOCAL_DEBUG, name: value})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert name in result.stderr
    assert "MARKER" not in result.stderr + result.stdout


def test_every_try_fits_in_the_send_window() -> None:
    """The longest wait there can be, at the most tries, with all the
    jitter."""
    waits = [
        min(
            settings.WEBHOOK_RETRY_BASE_SECONDS * settings.WEBHOOK_RETRY_FACTOR**n,
            settings.WEBHOOK_RETRY_MAX_SECONDS,
        )
        for n in range(10 - 1)
    ]

    assert sum(waits) * 1.25 < settings.WEBHOOK_SEND_WINDOW_HOURS * 3600
    # About a day at the default number of tries (#86).
    assert 18 <= sum(waits[: 8 - 1]) / 3600 <= 24


def test_a_running_try_ends_before_its_lease() -> None:
    from apps.webhooks.tasks import deliver_event

    assert deliver_event.time_limit is not None
    assert deliver_event.time_limit < settings.WEBHOOK_LEASE_SECONDS


def test_an_endpoint_is_not_turned_off_before_an_event_had_its_whole_chance() -> None:
    """An event from the start of an outage is tried until the send window
    ends (#87)."""
    assert settings.WEBHOOK_DISABLE_AFTER_HOURS == 72
    assert settings.WEBHOOK_DISABLE_AFTER_HOURS >= settings.WEBHOOK_SEND_WINDOW_HOURS


def test_an_outage_over_midnight_alone_turns_nothing_off() -> None:
    """It can end events on two days (#87)."""
    assert settings.WEBHOOK_DISABLE_AFTER_DAYS_WITH_LOST_EVENTS == 3
