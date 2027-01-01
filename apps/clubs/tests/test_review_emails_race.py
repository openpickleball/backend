"""Two runs that tell moderators of the same review (#977, ADR 0184).

Each locks the review row, so the second waits (seen in
``pg_stat_activity``), then finds the review told and queues nothing. Runs
in real transactions. Every wait is bounded. Made-up data only.
"""

import threading
import time

import pytest
from allauth.account.models import EmailAddress
from django.db import connection, transaction

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import OrganizerRereview, RereviewTrigger
from apps.clubs.review_emails import tell_moderators
from apps.clubs.tests.factories import OrganizerFactory
from apps.clubs.tests.review_email_builders import told

pytestmark = pytest.mark.django_db(transaction=True)


def _waits_on_a_lock(timeout: float = 10.0) -> bool:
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


def test_two_runs_at_once_queue_one_email(monkeypatch: pytest.MonkeyPatch) -> None:
    # The row stays in the outbox, to be counted.
    monkeypatch.setattr("apps.emails.services._enqueue", lambda pk: None)
    # A superuser: an earlier test's flush can leave no permission rows.
    account: User = UserFactory.create(is_staff=True, is_superuser=True)
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    OrganizerRereview.objects.create(
        organizer=OrganizerFactory.create(), trigger=RereviewTrigger.ADMIN_ADDED
    )
    started, release = threading.Event(), threading.Event()
    counts: dict[str, int] = {}
    errors: list[Exception] = []

    def first() -> None:
        try:
            with transaction.atomic():
                counts["first"] = tell_moderators()
                started.set()
                release.wait(timeout=15)
        except Exception as exc:
            errors.append(exc)
        finally:
            started.set()
            connection.close()

    def second() -> None:
        try:
            counts["second"] = tell_moderators()
        except Exception as exc:
            errors.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    threads[0].start()
    started.wait(timeout=10)
    threads[1].start()
    waited = _waits_on_a_lock()
    release.set()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []
    assert waited
    assert counts == {"first": 1, "second": 0}
    assert told() == [account.email]
