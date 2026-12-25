"""The daily email send budget (#37, ADR 0127).

Every email OPEN queues is counted once its transaction commits, in one
cache key per UTC day. Digests of match notices reserve a send first and
wait for the next day once the day's count reaches the budget less the
reserve. Nothing else ever waits. Made-up values only.
"""

import logging
from datetime import date
from unittest import mock

import pytest
from django.core.cache import cache
from django.core.mail import EmailMessage
from django.test import override_settings
from pytest_django import DjangoCaptureOnCommitCallbacks
from redis.exceptions import ConnectionError as RedisConnectionError

from apps.emails import budget
from apps.emails.services import queue_email

DAY = date(2026, 12, 10)
NEXT_DAY = date(2026, 12, 11)


@pytest.fixture(autouse=True)
def _day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(budget, "_today", lambda: DAY)


def _used(day: date = DAY) -> int | None:
    value = cache.get(budget.counter_key(day))
    return None if value is None else int(value)


def _move_to(monkeypatch: pytest.MonkeyPatch, day: date) -> None:
    monkeypatch.setattr(budget, "_today", lambda: day)


def test_the_counter_key_names_the_utc_day() -> None:
    assert budget.counter_key(DAY) == "email-budget:2026-12-10"


def test_count_send_adds_one_and_returns_the_day_count() -> None:
    assert budget.count_send() == 1
    assert budget.count_send() == 2
    assert _used() == 2


def test_the_counter_expires_after_two_days() -> None:
    with mock.patch.object(cache, "add", wraps=cache.add) as add:
        budget.count_send()
    add.assert_any_call(budget.counter_key(DAY), 0, budget.COUNTER_TTL_SECONDS)
    assert budget.COUNTER_TTL_SECONDS == 2 * 24 * 60 * 60


def test_each_utc_day_has_its_own_count(monkeypatch: pytest.MonkeyPatch) -> None:
    budget.count_send()
    _move_to(monkeypatch, NEXT_DAY)

    assert budget.count_send() == 1
    assert _used(DAY) == 1
    assert _used(NEXT_DAY) == 1


@override_settings(EMAIL_DAILY_BUDGET=10, EMAIL_DIGEST_RESERVE=3)
def test_a_digest_reserves_a_send_below_the_budget_less_the_reserve() -> None:
    for _ in range(7):
        assert budget.reserve_digest_send() == DAY
    assert _used() == 7

    assert budget.reserve_digest_send() is None
    assert _used() == 7


@override_settings(EMAIL_DAILY_BUDGET=10, EMAIL_DIGEST_RESERVE=3)
def test_other_sends_use_the_reserve_and_go_past_the_budget() -> None:
    for _ in range(12):
        budget.count_send()

    assert _used() == 12
    assert budget.reserve_digest_send() is None
    assert _used() == 12


@override_settings(EMAIL_DAILY_BUDGET=10, EMAIL_DIGEST_RESERVE=3)
def test_digests_send_again_on_the_next_day(monkeypatch: pytest.MonkeyPatch) -> None:
    for _ in range(7):
        budget.reserve_digest_send()
    assert budget.reserve_digest_send() is None

    _move_to(monkeypatch, NEXT_DAY)

    assert budget.reserve_digest_send() == NEXT_DAY


@override_settings(EMAIL_DAILY_BUDGET=10, EMAIL_DIGEST_RESERVE=0)
def test_a_released_reservation_is_given_back() -> None:
    day = budget.reserve_digest_send()
    assert day == DAY
    budget.release_digest_send(day)

    assert _used() == 0


@override_settings(EMAIL_DAILY_BUDGET=10, EMAIL_BUDGET_WARNING_PERCENT=80)
def test_a_warning_is_logged_once_when_the_count_reaches_the_threshold(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="apps.emails.budget"):
        for _ in range(7):
            budget.count_send()
        assert caplog.messages == []
        budget.count_send()
        budget.count_send()

    assert caplog.messages == ["Email budget: 8 of 10 daily sends used."]


@override_settings(EMAIL_DAILY_BUDGET=4, EMAIL_BUDGET_WARNING_PERCENT=50)
def test_a_warning_is_logged_once_when_the_budget_is_reached(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="apps.emails.budget"):
        for _ in range(6):
            budget.count_send()

    assert caplog.messages == [
        "Email budget: 2 of 4 daily sends used.",
        "Email budget reached: 4 of 4 daily sends used; digests wait for the next day.",
    ]


@override_settings(EMAIL_DAILY_BUDGET=4, EMAIL_BUDGET_WARNING_PERCENT=50)
def test_the_warnings_come_again_on_the_next_day(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    budget.count_send()
    budget.count_send()
    _move_to(monkeypatch, NEXT_DAY)
    caplog.clear()

    with caplog.at_level(logging.WARNING, logger="apps.emails.budget"):
        budget.count_send()
        budget.count_send()

    assert caplog.messages == ["Email budget: 2 of 4 daily sends used."]


@override_settings(EMAIL_DAILY_BUDGET=10)
def test_the_deferral_is_logged_once_a_day(caplog: pytest.LogCaptureFixture) -> None:
    budget.count_send()
    with caplog.at_level(logging.WARNING, logger="apps.emails.budget"):
        budget.note_deferred(3)
        budget.note_deferred(2)

    assert caplog.messages == [
        "Email digests deferred: 3 accounts waiting, 1 of 10 daily sends used."
    ]


def _broken_cache() -> "mock._patch[mock.MagicMock]":
    return mock.patch.object(cache, "add", side_effect=RedisConnectionError("x"))


def test_count_send_never_raises_on_a_cache_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with _broken_cache(), caplog.at_level(logging.WARNING, logger="apps.emails.budget"):
        assert budget.count_send() is None

    assert caplog.messages == ["Could not count an email send (ConnectionError)."]


def test_a_digest_waits_on_a_cache_error(caplog: pytest.LogCaptureFixture) -> None:
    with (
        _broken_cache(),
        caplog.at_level(logging.WARNING, logger="apps.emails.budget"),
        pytest.raises(budget.BudgetUnavailable),
    ):
        budget.reserve_digest_send()

    assert caplog.messages == ["Could not reserve a digest send (ConnectionError)."]


def test_a_missing_key_on_incr_is_a_cache_error() -> None:
    with mock.patch.object(cache, "incr", side_effect=ValueError("gone")):
        assert budget.count_send() is None
        with pytest.raises(budget.BudgetUnavailable):
            budget.reserve_digest_send()


def test_release_and_the_deferral_note_never_raise() -> None:
    with mock.patch.object(cache, "decr", side_effect=OSError("x")):
        budget.release_digest_send(DAY)
    with _broken_cache():
        budget.note_deferred(1)


# queue_email counts each email once it commits.


def _message() -> EmailMessage:
    return EmailMessage(
        "Made-up subject",
        "Made-up body",
        "OPEN <noreply@example.org>",
        ["budget-recipient@example.org"],
    )


@pytest.mark.django_db
def test_queue_email_counts_after_commit(
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        queue_email(_message(), template="account/email/made_up")
    assert _used() is None

    for callback in callbacks:
        callback()

    assert _used() == 1


@pytest.mark.django_db
def test_queue_email_can_skip_the_count(
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        queue_email(_message(), template="account/email/made_up", counted=False)

    assert _used() is None


@pytest.mark.django_db
@override_settings(EMAIL_DAILY_BUDGET=2, EMAIL_DIGEST_RESERVE=1)
def test_queue_email_still_sends_past_the_budget(
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    from django.core import mail

    for _ in range(3):
        budget.count_send()

    with django_capture_on_commit_callbacks(execute=True):
        queue_email(_message(), template="account/email/password_reset_key")

    assert len(mail.outbox) == 1
    assert _used() == 4


@pytest.mark.django_db
def test_queue_email_sends_on_a_cache_error(
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    from django.core import mail

    with _broken_cache(), django_capture_on_commit_callbacks(execute=True):
        queue_email(_message(), template="account/email/password_reset_key")

    assert len(mail.outbox) == 1


@override_settings(EMAIL_DAILY_BUDGET=10)
def test_rating_change_emails_have_their_own_deferral_note(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="apps.emails.budget"):
        budget.note_deferred(4)
        budget.note_deferred(3, kind="rating_changes")
        budget.note_deferred(2, kind="rating_changes")

    assert caplog.messages == [
        "Email digests deferred: 4 accounts waiting, None of 10 daily sends used.",
        "Rating change emails deferred: 3 accounts waiting, None of 10 daily sends "
        "used.",
    ]


def test_a_failed_deferral_note_names_the_kind(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with _broken_cache(), caplog.at_level(logging.WARNING, logger="apps.emails.budget"):
        budget.note_deferred(1)
        budget.note_deferred(1, kind="rating_changes")

    assert caplog.messages == [
        "Could not note deferred email digests (ConnectionError).",
        "Could not note deferred rating change emails (ConnectionError).",
    ]
