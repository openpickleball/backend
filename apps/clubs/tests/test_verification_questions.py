"""Moderator Questions and the stale request close (#394, ADR 0064 as
amended).

A moderator asks an open request's Organizer for more information with a
note, one Audit Event without the note, and an email to each active admin
that does not quote it. A request closes on its own only when its open
question went unanswered for ``ORGANIZER_VERIFICATION_REQUEST_DAYS`` days
from when it was asked; a request with no question never does. The close
records one event with rule ``unanswered`` and emails each admin. Safe to
run twice. Made-up data only.
"""

from datetime import timedelta
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.auth.models import Group
from django.test import override_settings
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs import verification_questions
from apps.clubs.emails import render_verification_notice
from apps.clubs.models import (
    MemberRole,
    OrganizerVerificationQuestion,
    OrganizerVerificationRequest,
)
from apps.clubs.tests.factories import OrganizerMemberFactory, verification_request
from apps.clubs.verification_questions import (
    NotAllowedToAsk,
    QuestionRefused,
    ask_question,
    close_stale_requests,
)
from apps.clubs.verification_requests import blank_free_text
from apps.emails.models import QueuedEmail
from apps.emails.tests.hygiene import assert_clean_message, assert_clean_template
from apps.matches.permissions import MODERATOR_GROUP

pytestmark = pytest.mark.django_db

NOTE = "Made-up question: which club hosts the made-up ladder?"
TEMPLATES = Path(settings.BASE_DIR) / "templates" / "clubs" / "email"


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _after(event: AuditEvent) -> dict[str, object]:
    assert isinstance(event.after, dict)
    return event.after


def _events(action: str) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action).order_by("pk"))


def _request_with_admins() -> tuple[OrganizerVerificationRequest, list[User]]:
    request = verification_request()
    admins = []
    for _ in range(2):
        admin: User = UserFactory.create()
        OrganizerMemberFactory.create(
            organizer=request.organizer, account=admin, role=MemberRole.ADMIN
        )
        admins.append(admin)
    inactive: User = UserFactory.create(is_active=False)
    OrganizerMemberFactory.create(
        organizer=request.organizer, account=inactive, role=MemberRole.ADMIN
    )
    manager: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=request.organizer, account=manager)
    return request, admins


def _run_callbacks(capture: object, change: object) -> object:
    """Run ``change``, then its on_commit callbacks only (not the send
    tasks they queue), so the queued rows stay to be read."""
    with capture(execute=False) as callbacks:  # type: ignore[operator]
        result = change()  # type: ignore[operator]
    assert not QueuedEmail.objects.exists()
    for callback in callbacks:
        callback()
    return result


def _age(question: OrganizerVerificationQuestion, delta: timedelta) -> None:
    OrganizerVerificationQuestion.objects.filter(pk=question.pk).update(
        asked_at=timezone.now() - delta
    )


# Asking


def test_a_moderator_asks_with_one_event_and_no_note_in_it() -> None:
    request, _ = _request_with_admins()
    moderator = _moderator()

    question = ask_question(request, actor=moderator, note=NOTE)

    assert question.note == NOTE
    assert question.is_open
    [event] = _events(AuditAction.ORGANIZER_VERIFICATION_REQUEST_QUESTION)
    assert event.actor_user_id == moderator.pk
    assert event.target_object_id == str(request.pk)
    assert set(_after(event)) == {"question", "asked_at"}
    assert _after(event)["question"] == "asked"
    assert NOTE not in str(_after(event))
    assert NOTE not in event.reason


def test_each_active_admin_gets_one_email_that_does_not_quote_the_note(
    django_capture_on_commit_callbacks: object,
) -> None:
    request, admins = _request_with_admins()

    moderator = _moderator()
    question = _run_callbacks(
        django_capture_on_commit_callbacks,
        lambda: ask_question(request, actor=moderator, note=NOTE),
    )
    assert isinstance(question, OrganizerVerificationQuestion)

    rows = list(QueuedEmail.objects.order_by("to"))
    assert sorted(row.to for row in rows) == sorted(a.email for a in admins)
    answer_by = (
        question.asked_at + timedelta(days=settings.ORGANIZER_VERIFICATION_REQUEST_DAYS)
    ).date()
    for row in rows:
        for part in (row.subject, row.body, row.html):
            assert NOTE not in part
            assert "made-up ladder" not in part
        assert request.organizer.public_code in row.body
        assert answer_by.isoformat() in row.body
        assert request.organizer.name not in row.body


def test_a_rolled_back_question_queues_nothing() -> None:
    request, _ = _request_with_admins()

    ask_question(request, actor=_moderator(), note=NOTE)

    # No on_commit callbacks ran: nothing is queued before commit.
    assert not QueuedEmail.objects.exists()


def test_a_member_moderator_and_a_non_moderator_may_not_ask() -> None:
    request, admins = _request_with_admins()
    member_moderator = _moderator()
    OrganizerMemberFactory.create(organizer=request.organizer, account=member_moderator)

    for actor in (member_moderator, UserFactory.create(), admins[0]):
        with pytest.raises(NotAllowedToAsk):
            ask_question(request, actor=actor, note=NOTE)

    assert not OrganizerVerificationQuestion.objects.exists()
    assert not _events(AuditAction.ORGANIZER_VERIFICATION_REQUEST_QUESTION)


@pytest.mark.parametrize(
    "note", ["", "   ", " padded ", "x" * 1001, "bad\x00char", "bell\x07"]
)
def test_a_blank_long_or_bad_note_is_refused(note: str) -> None:
    request, _ = _request_with_admins()

    with pytest.raises(QuestionRefused):
        ask_question(request, actor=_moderator(), note=note)

    assert not OrganizerVerificationQuestion.objects.exists()


def test_a_note_with_line_breaks_is_accepted() -> None:
    request, _ = _request_with_admins()

    question = ask_question(request, actor=_moderator(), note="Line one.\nLine two.")

    assert question.note == "Line one.\nLine two."


def test_a_second_question_while_one_is_open_is_refused() -> None:
    request, _ = _request_with_admins()
    moderator = _moderator()
    ask_question(request, actor=moderator, note=NOTE)

    with pytest.raises(QuestionRefused):
        ask_question(request, actor=moderator, note=NOTE)

    assert request.questions.count() == 1
    assert len(_events(AuditAction.ORGANIZER_VERIFICATION_REQUEST_QUESTION)) == 1


def test_a_closed_request_cannot_be_asked() -> None:
    request = verification_request(closed_at=timezone.now())

    with pytest.raises(QuestionRefused):
        ask_question(request, actor=_moderator(), note=NOTE)

    assert not OrganizerVerificationQuestion.objects.exists()


# The stale close


def test_a_request_with_no_question_never_closes_however_old() -> None:
    request, _ = _request_with_admins()
    OrganizerVerificationRequest.objects.filter(pk=request.pk).update(
        created_at=timezone.now() - timedelta(days=3650)
    )

    assert close_stale_requests() == 0

    request.refresh_from_db()
    assert request.is_open


def test_an_answered_question_never_closes_the_request() -> None:
    request, _ = _request_with_admins()
    question = ask_question(request, actor=_moderator(), note=NOTE)
    _age(question, timedelta(days=60))
    OrganizerVerificationQuestion.objects.filter(pk=question.pk).update(
        answered_at=timezone.now()
    )

    assert close_stale_requests() == 0
    request.refresh_from_db()
    assert request.is_open


def test_a_question_just_under_the_days_does_not_close_it() -> None:
    request, _ = _request_with_admins()
    question = ask_question(request, actor=_moderator(), note=NOTE)
    _age(question, timedelta(days=13, hours=23))

    assert close_stale_requests() == 0
    request.refresh_from_db()
    assert request.is_open


def test_an_unanswered_question_past_the_days_closes_it_once(
    django_capture_on_commit_callbacks: object,
) -> None:
    request, admins = _request_with_admins()
    question = ask_question(request, actor=_moderator(), note=NOTE)
    _age(question, timedelta(days=14))

    QueuedEmail.objects.all().delete()
    assert _run_callbacks(django_capture_on_commit_callbacks, close_stale_requests) == 1
    with django_capture_on_commit_callbacks(execute=False) as again:  # type: ignore[operator]
        assert close_stale_requests() == 0
    assert again == []

    request.refresh_from_db()
    assert not request.is_open
    [event] = _events(AuditAction.ORGANIZER_VERIFICATION_REQUEST_CLOSE)
    assert event.actor_user_id is None
    assert _after(event)["rule"] == "unanswered"
    assert set(_after(event)) == {"closed_at", "rule"}
    assert NOTE not in event.reason
    closed = QueuedEmail.objects.filter(subject__contains="closed")
    assert sorted(row.to for row in closed) == sorted(a.email for a in admins)
    for row in closed:
        assert NOTE not in row.body
        assert request.organizer.public_code in row.body


@override_settings(ORGANIZER_VERIFICATION_REQUEST_DAYS=3)
def test_the_days_come_from_the_setting() -> None:
    request, _ = _request_with_admins()
    question = ask_question(request, actor=_moderator(), note=NOTE)
    _age(question, timedelta(days=3))

    assert close_stale_requests() == 1


def test_an_answer_after_the_candidate_read_keeps_it_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The close checks the question again under the request lock."""
    request, _ = _request_with_admins()
    question = ask_question(request, actor=_moderator(), note=NOTE)
    _age(question, timedelta(days=20))
    real = verification_questions._close_one

    def answered_first(request_id: int, question_id: int, now: object) -> bool:
        OrganizerVerificationQuestion.objects.filter(pk=question_id).update(
            answered_at=timezone.now()
        )
        return real(request_id, question_id, now)  # type: ignore[arg-type]

    monkeypatch.setattr(verification_questions, "_close_one", answered_first)

    assert close_stale_requests() == 0
    request.refresh_from_db()
    assert request.is_open


def test_a_database_error_on_one_request_is_counted_and_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from django.db import DatabaseError

    first, _ = _request_with_admins()
    second, _ = _request_with_admins()
    moderator = _moderator()
    for request in (first, second):
        _age(ask_question(request, actor=moderator, note=NOTE), timedelta(days=20))
    real = verification_questions._close_one

    def broken(request_id: int, question_id: int, now: object) -> bool:
        if request_id == first.pk:
            raise DatabaseError("made-up")
        return real(request_id, question_id, now)  # type: ignore[arg-type]

    monkeypatch.setattr(verification_questions, "_close_one", broken)

    with pytest.raises(verification_questions.StaleCloseFailed) as raised:
        close_stale_requests()

    assert raised.value.failed == 1
    second.refresh_from_db()
    first.refresh_from_db()
    assert not second.is_open
    assert first.is_open


# Account deletion


def test_blank_free_text_blanks_the_question_notes() -> None:
    request, _ = _request_with_admins()
    ask_question(request, actor=_moderator(), note=NOTE)

    blank_free_text(request.organizer_id)

    assert request.questions.get().note == ""


# Templates


def test_the_templates_are_clean() -> None:
    files = sorted(TEMPLATES.glob("verification_request_notice_*"))

    assert [f.name for f in files] == [
        "verification_request_notice_message.html",
        "verification_request_notice_message.txt",
        "verification_request_notice_subject.txt",
    ]
    for path in files:
        assert_clean_template(path)


@pytest.mark.parametrize("kind", ["question", "closed"])
def test_each_kind_renders_clean(kind: str) -> None:
    message = render_verification_notice(
        "made.up.admin@example.com",
        kind=kind,
        organizer_code="G-MADE-UP1",
        answer_by=timezone.now(),
    )

    assert_clean_message(message)
    assert "G-MADE-UP1" in str(message.body)
    assert "{" not in str(message.body)
    assert "made.up.admin" not in str(message.body)
