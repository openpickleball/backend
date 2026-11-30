"""Moderator Questions on Verification Requests and the stale close (#394,
ADR 0064 as amended).

A moderator asks an open request's Organizer for more information with
``ask_question``: an Account ``apps.clubs.reports.may_close`` allows
(active, with ``clubs.verify_organizer``, not a member of the
Organizer), a note of 1 to 1000 characters by the request note's rules,
on an open request with no open question. It records one
``organizer_verification_request.question`` Audit Event (the moderator as
actor, the request as target, only the times, never the note) and, once
it commits, emails each active admin member of the Organizer that a
question was asked, with the answer-by time in UTC (to the minute) and
no quote of the note.
The admins read the note through ``get_organizer_verification_request``
and answer only by updating the request's form
(``apps.clubs.self_service.update_verification_request``).

The daily task (``close_stale_requests``) closes a request only when its
open question was asked at least ``ORGANIZER_VERIFICATION_REQUEST_DAYS``
days ago and is still unanswered: no actor, a fixed reason, rule
``unanswered``, and one email to each active admin. A request no
moderator asked about never closes on its own.

Lock order: ``ask_question`` and the stale close lock only the request
row ``FOR UPDATE`` (``of=("self",)``: the joined Organizer row is read,
never locked), so they cannot cycle with
``verify_organizer`` (Organizer, then request) or the update (Account,
Clubs, Organizer, request, question). The stale close reads the question
again under the request lock, so an answer that committed first keeps the
request open.
"""

import logging
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Final

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import DatabaseError, transaction
from django.utils import timezone

from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.clubs.emails import (
    NOTICE_CLOSED,
    NOTICE_QUESTION,
    VERIFICATION_REQUEST_NOTICE,
    render_verification_notice,
)
from apps.clubs.models import (
    MemberRole,
    OrganizerMember,
    OrganizerVerificationQuestion,
    OrganizerVerificationRequest,
)
from apps.clubs.reports import may_close
from apps.clubs.verification_requests import (
    NOTE_ALLOWED,
    NOTE_MAX_LENGTH,
    RULE_UNANSWERED,
    close_locked_request,
    free_text_ok,
)
from apps.emails.services import queue_email

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser, _User

logger = logging.getLogger(__name__)

# Fixed texts, never a submitted value.
NOT_ALLOWED_MESSAGE: Final = (
    "Only a moderator who is not a member of the organizer may ask it a question."
)
NOTE_MESSAGE: Final = (
    "Write the question in 1 to 1000 characters, with no control characters."
)
CLOSED_MESSAGE: Final = "The request is closed."
OPEN_QUESTION_MESSAGE: Final = "The request already has an open question."
STALE_REASON: Final = "The organizer did not answer a moderator's question in time."


class NotAllowedToAsk(PermissionError):
    """The actor may not ask about this request."""

    def __init__(self) -> None:
        super().__init__(NOT_ALLOWED_MESSAGE)


class QuestionRefused(ValueError):
    """The note or the request's state refuses the question. Fixed text."""


class StaleCloseFailed(RuntimeError):
    """Some stale requests could not be closed. The message gives only the
    count."""

    def __init__(self, failed: int) -> None:
        self.failed = failed
        super().__init__(f"{failed} stale verification requests could not be closed.")


def answer_by(question: OrganizerVerificationQuestion) -> datetime:
    """When the time to answer ``question`` ends."""
    days: int = settings.ORGANIZER_VERIFICATION_REQUEST_DAYS
    return question.asked_at + timedelta(days=days)


def note_ok(note: object) -> bool:
    """Whether ``note`` is a question the request note's rules allow:
    trimmed, not blank, at most 1000 characters, line breaks and tabs only
    as control characters."""
    return (
        isinstance(note, str)
        and bool(note)
        and free_text_ok(note, max_length=NOTE_MAX_LENGTH, allowed=NOTE_ALLOWED)
    )


def ask_question(
    request: OrganizerVerificationRequest,
    *,
    actor: "_User | AnonymousUser",
    note: str,
) -> OrganizerVerificationQuestion:
    """Ask ``request``'s Organizer for more information with ``note``.

    Raises ``NotAllowedToAsk`` for an actor ``may_close`` refuses, and
    ``QuestionRefused`` for a bad note, a closed request, or one with an
    open question, writing nothing.
    """
    if not may_close(actor, request.organizer_id):
        raise NotAllowedToAsk
    if not note_ok(note):
        raise QuestionRefused(NOTE_MESSAGE)
    with transaction.atomic():
        locked = (
            OrganizerVerificationRequest.objects.select_for_update(of=("self",))
            .select_related("organizer")
            .get(pk=request.pk)
        )
        if locked.closed_at is not None:
            raise QuestionRefused(CLOSED_MESSAGE)
        if locked.questions.filter(answered_at__isnull=True).exists():
            raise QuestionRefused(OPEN_QUESTION_MESSAGE)
        question = OrganizerVerificationQuestion.objects.create(
            request=locked, note=note
        )
        record_event(
            action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_QUESTION,
            target=locked,
            actor=actor,
            # Never the note: it is free text that may name a person.
            after={"question": "asked", "asked_at": question.asked_at.isoformat()},
        )
        transaction.on_commit(
            partial(
                send_notices,
                organizer_id=locked.organizer_id,
                organizer_code=locked.organizer.public_code,
                kind=NOTICE_QUESTION,
                answer_by=answer_by(question),
            )
        )
    return question


def close_stale_requests(now: datetime | None = None) -> int:
    """Close every open request whose open question went unanswered for
    ``ORGANIZER_VERIFICATION_REQUEST_DAYS`` days. Returns how many.

    Each in its own transaction, checked again under the request lock.
    Safe to run twice. A database error on one request is logged by row
    id and the run goes on, then raises ``StaleCloseFailed`` with how many
    failed.
    """
    now = now or timezone.now()
    days: int = settings.ORGANIZER_VERIFICATION_REQUEST_DAYS
    candidates = list(
        OrganizerVerificationQuestion.objects.filter(
            answered_at__isnull=True,
            request__closed_at__isnull=True,
            asked_at__lte=now - timedelta(days=days),
        )
        .order_by("request_id", "pk")
        .values_list("request_id", "pk")
    )
    closed = 0
    failed = 0
    for request_id, question_id in candidates:
        try:
            if _close_one(request_id, question_id, now):
                closed += 1
        except DatabaseError:
            failed += 1
            logger.error("Could not close stale verification request %s.", request_id)
    if failed:
        raise StaleCloseFailed(failed)
    return closed


def _close_one(request_id: int, question_id: int, now: datetime) -> bool:
    days: int = settings.ORGANIZER_VERIFICATION_REQUEST_DAYS
    with transaction.atomic():
        locked = (
            OrganizerVerificationRequest.objects.select_for_update(of=("self",))
            .select_related("organizer")
            .filter(pk=request_id)
            .first()
        )
        if locked is None or locked.closed_at is not None:
            return False
        question = OrganizerVerificationQuestion.objects.filter(
            pk=question_id, request_id=request_id, answered_at__isnull=True
        ).first()
        if question is None or question.asked_at > now - timedelta(days=days):
            return False
        close_locked_request(
            locked, actor=None, reason=STALE_REASON, rule=RULE_UNANSWERED
        )
        transaction.on_commit(
            partial(
                send_notices,
                organizer_id=locked.organizer_id,
                organizer_code=locked.organizer.public_code,
                kind=NOTICE_CLOSED,
                answer_by=answer_by(question),
            )
        )
    return True


def send_notices(
    *, organizer_id: int, organizer_code: str, kind: str, answer_by: datetime
) -> int:
    """Queue one notice to each active admin member of the Organizer.
    Returns how many. Runs after the change committed; a failure is
    logged by row id and error class only and never fails the caller."""
    try:
        addresses = list(
            get_user_model()
            .objects.filter(
                pk__in=OrganizerMember.objects.filter(
                    organizer_id=organizer_id, role=MemberRole.ADMIN
                ).values("account_id"),
                is_active=True,
            )
            .order_by("pk")
            .values_list("email", flat=True)
        )
    except SoftTimeLimitExceeded:
        # A task out of time stops; never swallowed.
        raise
    except Exception as exc:
        # The broad catch is safe: the change has committed, and a notice
        # is never worth failing the caller over.
        _failed(organizer_id, exc)
        return 0
    sent = 0
    for address in addresses:
        try:
            queue_email(
                render_verification_notice(
                    address,
                    kind=kind,
                    organizer_code=organizer_code,
                    answer_by=answer_by,
                ),
                template=VERIFICATION_REQUEST_NOTICE,
            )
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            # Per recipient, so one failure never drops the others.
            _failed(organizer_id, exc)
            continue
        sent += 1
    return sent


def _failed(organizer_id: int, exc: Exception) -> None:
    # The row id and the class only: an error's text can quote an address.
    logger.warning(
        "Could not queue verification request notices for organizer %s (%s).",
        organizer_id,
        type(exc).__name__,
    )
