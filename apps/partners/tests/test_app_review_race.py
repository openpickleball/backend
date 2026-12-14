"""App reviews opened and closed at the same time (#560, ADR 0128).

The daily count and every close take the application row ``FOR UPDATE``
first, so each waits for the other (seen in ``pg_stat_activity``) and then
sees what it committed. Runs in real transactions with the Audit Events
switched off, so no audit row is left for the teardown's flush. Every wait
is bounded. Made-up data only.
"""

import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.db import connection, transaction

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import FlagReason, FlagRule, MatchFlag
from apps.matches.tests.factories import MatchFactory, direct_application
from apps.partners import approval, reviews
from apps.partners.approval import (
    clear_application_review,
    revoke_application,
    withdraw_direct,
)
from apps.partners.models import ApplicationReview, PartnerApplication
from apps.partners.reviews import open_flag_reviews

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db(transaction=True)

REASON = "Made-up moderator reason."


@pytest.fixture(autouse=True)
def no_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (approval, reviews):
        monkeypatch.setattr(module, "record_event", lambda **kwargs: None)


@pytest.fixture
def application() -> PartnerApplication:
    """An application with direct authority and three counted flags."""
    made = direct_application()
    _flags(made)
    return made


@pytest.fixture
def moderator() -> "_User":
    account: _User = UserFactory.create(mfa=True)
    # An earlier transactional test's flush can leave no permission rows.
    permission, _created = Permission.objects.get_or_create(
        codename="review_partnerapplication",
        content_type=ContentType.objects.get_for_model(PartnerApplication),
        defaults={"name": "Can review partner applications"},
    )
    account.user_permissions.add(permission)
    return account


def _flags(application: PartnerApplication) -> None:
    # Not trial matches, so a revocation has none to void and queues
    # nothing.
    for _ in range(3):
        MatchFlag.objects.create(
            match=MatchFactory.create(
                direct=True, submitted_by_application=application
            ),
            reason=FlagReason.UNUSUAL_SUBMISSION,
            rule=FlagRule.DAILY_VOLUME,
        )


def _waits_on_a_lock(timeout: float = 10.0) -> bool:
    """True once another backend of this database waits on a lock."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() "
                "AND wait_event_type = 'Lock' AND pid <> pg_backend_pid()"
            )
            row = cursor.fetchone()
        if row is not None and row[0] > 0:
            return True
        time.sleep(0.05)
    return False


def _race[First, Second](
    first: Callable[[], First], second: Callable[[], Second]
) -> tuple[First, Second]:
    """Run ``first`` in a transaction held open until ``second`` waits on a
    lock, then commit it. Returns both results, and fails when ``second``
    was never seen waiting."""
    started = threading.Event()
    release = threading.Event()
    errors: list[Exception] = []
    firsts: list[First] = []
    seconds: list[Second] = []

    def hold() -> None:
        try:
            with transaction.atomic():
                firsts.append(first())
                started.set()
                release.wait(timeout=15)
        except Exception as exc:
            errors.append(exc)
        finally:
            started.set()
            connection.close()

    def run() -> None:
        try:
            seconds.append(second())
        except Exception as exc:
            errors.append(exc)
        finally:
            connection.close()

    holder = threading.Thread(target=hold)
    runner = threading.Thread(target=run)
    holder.start()
    started.wait(timeout=10)
    runner.start()
    waited = _waits_on_a_lock()
    release.set()
    holder.join(timeout=30)
    runner.join(timeout=30)
    assert errors == []
    assert waited
    return firsts[0], seconds[0]


def _review() -> ApplicationReview:
    return ApplicationReview.objects.get()


def test_two_runs_at_once_open_one(application: PartnerApplication) -> None:
    assert _race(open_flag_reviews, open_flag_reviews) == (1, 0)

    assert _review().application_id == application.pk


def test_a_run_waiting_for_a_revocation_opens_none(
    application: PartnerApplication, moderator: "_User"
) -> None:
    revoked, opened = _race(
        lambda: revoke_application(application, actor=moderator, reason=REASON),
        open_flag_reviews,
    )

    assert (revoked, opened) == (True, 0)
    assert not ApplicationReview.objects.exists()


def test_a_revocation_waiting_for_a_run_closes_what_it_opened(
    application: PartnerApplication, moderator: "_User"
) -> None:
    opened, revoked = _race(
        open_flag_reviews,
        lambda: revoke_application(application, actor=moderator, reason=REASON),
    )

    assert (opened, revoked) == (1, True)
    assert _review().close_rule == "application_revoked"


def test_a_run_waiting_for_a_withdrawal_opens_none(
    application: PartnerApplication, moderator: "_User"
) -> None:
    withdrawn, opened = _race(
        lambda: withdraw_direct(application, actor=moderator, reason=REASON),
        open_flag_reviews,
    )

    assert (withdrawn, opened) == (True, 0)
    assert not ApplicationReview.objects.exists()


def test_a_withdrawal_waiting_for_a_run_closes_what_it_opened(
    application: PartnerApplication, moderator: "_User"
) -> None:
    opened, withdrawn = _race(
        open_flag_reviews,
        lambda: withdraw_direct(application, actor=moderator, reason=REASON),
    )

    assert (opened, withdrawn) == (1, True)
    assert _review().close_rule == "direct_approval_ended"


def test_a_clear_waiting_for_a_revocation_changes_nothing(
    application: PartnerApplication, moderator: "_User"
) -> None:
    open_flag_reviews()
    review = _review()

    revoked, cleared = _race(
        lambda: revoke_application(application, actor=moderator, reason=REASON),
        lambda: clear_application_review(review, actor=moderator, reason=REASON),
    )

    assert (revoked, cleared) == (True, False)
    assert _review().close_rule == "application_revoked"


def test_a_revocation_waiting_for_a_clear_keeps_the_clear(
    application: PartnerApplication, moderator: "_User"
) -> None:
    open_flag_reviews()
    review = _review()

    cleared, revoked = _race(
        lambda: clear_application_review(review, actor=moderator, reason=REASON),
        lambda: revoke_application(application, actor=moderator, reason=REASON),
    )

    assert (cleared, revoked) == (True, True)
    assert _review().close_rule == "moderator"


def test_a_run_that_overlaps_a_clear_does_not_open_it_again(
    application: PartnerApplication,
    moderator: "_User",
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The run read its list before the clear, so the application was not a
    candidate only because its review was open: give it the candidate as a
    run that started before the review opened would hold it."""
    open_flag_reviews()
    review = _review()
    stale = PartnerApplication.objects.get(pk=application.pk)
    now = review.opened_at

    cleared, reopened = _race(
        lambda: clear_application_review(review, actor=moderator, reason=REASON),
        lambda: reviews._open_one(stale, 3, now),
    )

    assert (cleared, reopened) == (True, False)
    assert ApplicationReview.objects.count() == 1


def test_two_clears_at_once_record_one(
    application: PartnerApplication, moderator: "_User"
) -> None:
    open_flag_reviews()
    first = _review()
    second = _review()

    assert _race(
        lambda: clear_application_review(first, actor=moderator, reason=REASON),
        lambda: clear_application_review(second, actor=moderator, reason=REASON),
    ) == (True, False)
