"""The day's email budget sends one Sentry event at the warning share and one at
the budget (#955). The emails go out as before. Made-up values only."""

import logging
from datetime import date
from typing import Any
from unittest import mock

import pytest
import sentry_sdk
from celery.exceptions import SoftTimeLimitExceeded
from django.core.cache import cache
from django.test import override_settings
from redis.exceptions import ConnectionError as RedisConnectionError

from apps.emails import budget
from config.tests.sentry_client import items

DAY = date(2026, 12, 30)

pytestmark = pytest.mark.usefixtures("sentry_on")


@pytest.fixture(autouse=True)
def _limits(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.EMAIL_DAILY_BUDGET = 10
    settings.EMAIL_BUDGET_WARNING_PERCENT = 80
    settings.EMAIL_DIGEST_RESERVE = 0
    monkeypatch.setattr(budget, "_today", lambda: DAY)


def _kinds() -> list[str]:
    sentry_sdk.flush()
    return [event["tags"]["limit_alert"] for event in items("event")]


def _count(times: int) -> None:
    for _ in range(times):
        budget.count_send()


@pytest.mark.parametrize(
    ("sends", "kinds"),
    [
        (7, []),
        (8, ["daily-warning"]),
        (9, ["daily-warning"]),
        (10, ["daily-warning", "daily-reached"]),
        (15, ["daily-warning", "daily-reached"]),
    ],
)
def test_the_day_sends_one_event_at_each_limit(sends: int, kinds: list[str]) -> None:
    _count(sends)

    assert _kinds() == kinds


def test_the_events_say_what_is_used() -> None:
    _count(10)

    sentry_sdk.flush()
    warning, reached = items("event")
    assert warning["message"] == (
        "Email: 8 of 10 daily sends used on 2026-12-30 (UTC)."
    )
    assert warning["contexts"]["mail_limit"] == {
        "used": 8,
        "limit": 10,
        "source": "open",
        "period": "2026-12-30",
    }
    assert warning["fingerprint"] == ["email-limit", "daily-warning", "2026-12-30"]
    assert reached["message"] == (
        "Email: the daily limit is reached, with 10 of 10 sends used on "
        "2026-12-30 (UTC). Match notice digests and rating change emails wait for "
        "the next day. OPEN still tries to send every other email."
    )
    assert reached["contexts"]["mail_limit"]["used"] == 10


def test_a_digest_that_reserves_a_send_can_pass_the_limit_too() -> None:
    _count(7)

    assert budget.reserve_digest_send() == DAY

    assert _kinds() == ["daily-warning"]


def test_a_new_day_sends_again(monkeypatch: pytest.MonkeyPatch) -> None:
    _count(8)
    monkeypatch.setattr(budget, "_today", lambda: date(2026, 12, 31))
    _count(8)

    assert _kinds() == ["daily-warning", "daily-warning"]


@override_settings(EMAIL_BUDGET_WARNING_PERCENT=75, EMAIL_DAILY_BUDGET=3)
def test_the_share_of_any_budget_is_rounded_up() -> None:
    assert budget.warning_from() == 3
    assert budget.warning_share(3000) == 2250
    assert budget.warning_share(1) == 1


# What goes wrong never stops or repeats an email


def test_a_cache_error_at_the_flag_sends_no_event() -> None:
    _count(7)
    add = cache.add

    def broken(name: str, *args: Any, **kwargs: Any) -> bool:
        if "warned" in name:
            raise RedisConnectionError("made up")
        return bool(add(name, *args, **kwargs))

    with mock.patch.object(cache, "add", side_effect=broken):
        assert budget.count_send() == 8
        assert budget.count_send() == 9

    assert _kinds() == []
    budget.count_send()
    assert _kinds() == ["daily-warning", "daily-reached"]


def test_a_failure_of_sentry_leaves_the_count_and_the_log_as_they_were(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _count(7)
    with (
        mock.patch.object(sentry_sdk, "capture_event", side_effect=RuntimeError),
        caplog.at_level(logging.WARNING, logger="apps.emails"),
    ):
        assert budget.count_send() == 8
        assert budget.reserve_digest_send() == DAY

    assert caplog.messages == [
        "Email budget: 8 of 10 daily sends used.",
        "An email limit alert was not sent (RuntimeError).",
    ]


def test_a_soft_time_limit_reaches_the_task_that_reserves() -> None:
    _count(7)
    with (
        mock.patch.object(
            sentry_sdk, "capture_event", side_effect=SoftTimeLimitExceeded
        ),
        pytest.raises(SoftTimeLimitExceeded),
    ):
        budget.reserve_digest_send()
