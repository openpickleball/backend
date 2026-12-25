"""Asking a question and the stale close lock only the request row (#394).

``verify_organizer``, ``update_verification_request``, and Account
deletion lock the Organizer before its requests. ``ask_question`` and the
stale close lock the request first, so they must never lock the
Organizer row too, or the orders cycle. A second connection takes the
Organizer row ``FOR UPDATE NOWAIT`` while each holds its request lock.
Runs in a real transaction and stops before any Audit Event is written
(the audit table refuses the teardown's flush once it has a row).
Made-up data only.
"""

from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import Permission
from django.db import OperationalError, connection
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.clubs import verification_questions
from apps.clubs.models import (
    Organizer,
    OrganizerVerificationQuestion,
    OrganizerVerificationRequest,
)
from apps.clubs.tests.factories import verification_request

pytestmark = pytest.mark.django_db(transaction=True)


class _Stop(Exception):
    """Ends the change after the probe, so nothing is written."""


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="clubs", codename="verify_organizer"
        )
    )
    return account


def _probe(organizer_id: int, probes: list[str]) -> Any:
    def probe(*args: Any, **kwargs: Any) -> Any:
        other = connection.copy()
        try:
            with other.cursor() as cursor:
                cursor.execute(
                    f"SELECT 1 FROM {Organizer._meta.db_table} "  # noqa: S608 - table name from the model, id is a parameter
                    "WHERE id = %s FOR UPDATE NOWAIT",
                    [organizer_id],
                )
            probes.append("acquired")
        except OperationalError:
            probes.append("refused")
        finally:
            other.close()
        raise _Stop

    return probe


def test_asking_does_not_lock_the_organizer(monkeypatch: pytest.MonkeyPatch) -> None:
    request = verification_request()
    probes: list[str] = []
    monkeypatch.setattr(
        verification_questions, "record_event", _probe(request.organizer_id, probes)
    )

    with pytest.raises(_Stop):
        verification_questions.ask_question(
            request, actor=_moderator(), note="Made-up question."
        )

    assert probes == ["acquired"]
    assert not OrganizerVerificationQuestion.objects.exists()
    assert not AuditEvent.objects.exists()


def test_the_stale_close_does_not_lock_the_organizer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = verification_request()
    question = OrganizerVerificationQuestion.objects.create(
        request=request, note="Made-up question."
    )
    OrganizerVerificationQuestion.objects.filter(pk=question.pk).update(
        asked_at=timezone.now() - timedelta(days=30)
    )
    probes: list[str] = []
    monkeypatch.setattr(
        verification_questions,
        "close_locked_request",
        _probe(request.organizer_id, probes),
    )

    with pytest.raises(_Stop):
        verification_questions.close_stale_requests()

    assert probes == ["acquired"]
    assert OrganizerVerificationRequest.objects.get(pk=request.pk).is_open
    assert not AuditEvent.objects.exists()
