"""Review fixes for the daily email budget (#37, ADR 0127).

A failed warning never refuses a reservation or reads as a failed count;
a reservation is given back on the day it was taken, also after
midnight; and counting never delays sending an email. Made-up values
only.
"""

import logging
from datetime import date
from typing import Any
from unittest import mock

import pytest
from django.core import mail
from django.core.cache import cache
from django.core.mail import EmailMessage
from django.test import override_settings
from pytest_django import DjangoCaptureOnCommitCallbacks
from redis.exceptions import ConnectionError as RedisConnectionError

from apps.emails import budget, services
from apps.emails.services import queue_email

DAY = date(2026, 12, 10)
NEXT_DAY = date(2026, 12, 11)


@pytest.fixture(autouse=True)
def _day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(budget, "_today", lambda: DAY)


def _used(day: date = DAY) -> int | None:
    value = cache.get(budget.counter_key(day))
    return None if value is None else int(value)


def _flags_fail() -> "mock._patch[mock.MagicMock]":
    add = cache.add

    def flag_add(key: str, *args: Any, **kwargs: Any) -> Any:
        if key.startswith("email-budget-"):
            raise RedisConnectionError("made-up")
        return add(key, *args, **kwargs)

    return mock.patch.object(cache, "add", side_effect=flag_add)


@override_settings(
    EMAIL_DAILY_BUDGET=10, EMAIL_DIGEST_RESERVE=0, EMAIL_BUDGET_WARNING_PERCENT=1
)
def test_a_failed_warning_keeps_the_reservation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with _flags_fail(), caplog.at_level(logging.WARNING, logger=budget.__name__):
        assert budget.reserve_digest_send() == DAY

    assert _used() == 1
    assert not any(m.startswith("Could not reserve") for m in caplog.messages)


@override_settings(
    EMAIL_DAILY_BUDGET=10, EMAIL_DIGEST_RESERVE=0, EMAIL_BUDGET_WARNING_PERCENT=1
)
def test_a_failed_warning_is_not_a_failed_count(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with _flags_fail(), caplog.at_level(logging.WARNING, logger=budget.__name__):
        assert budget.count_send() == 1

    assert not any(m.startswith("Could not count") for m in caplog.messages)


def test_a_cache_error_after_the_incr_gives_the_send_back() -> None:
    incr = cache.incr

    def incr_then_fail(*args: Any, **kwargs: Any) -> Any:
        incr(*args, **kwargs)
        raise RedisConnectionError("made-up")

    with (
        mock.patch.object(cache, "incr", side_effect=incr_then_fail),
        pytest.raises(budget.BudgetUnavailable),
    ):
        budget.reserve_digest_send()

    assert _used() == 0


def test_a_reservation_is_given_back_on_its_own_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    day = budget.reserve_digest_send()
    assert day == DAY
    monkeypatch.setattr(budget, "_today", lambda: NEXT_DAY)
    budget.count_send()

    budget.release_digest_send(day)

    assert _used(DAY) == 0
    assert _used(NEXT_DAY) == 1


def _message() -> EmailMessage:
    return EmailMessage(
        "Made-up subject",
        "Made-up body",
        "OPEN <noreply@example.org>",
        ["budget-recipient@example.org"],
    )


@pytest.mark.django_db
def test_counting_never_delays_the_send(
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    order: list[str] = []
    enqueue = services._enqueue

    def note_enqueue(row_id: int) -> None:
        order.append("enqueue")
        enqueue(row_id)

    def note_count() -> None:
        order.append("count")
        raise RuntimeError("made-up")

    with (
        mock.patch.object(services, "_enqueue", side_effect=note_enqueue),
        mock.patch.object(budget, "count_send", side_effect=note_count),
        django_capture_on_commit_callbacks(execute=True),
    ):
        queue_email(_message(), template="account/email/password_reset_key")

    assert order[0] == "enqueue"
    assert len(mail.outbox) == 1
