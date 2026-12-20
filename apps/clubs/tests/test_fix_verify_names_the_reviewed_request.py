"""After a withdrawal, a verify lands only on the request the moderator
named (#687).

An Organizer admin can withdraw the request a moderator read and send
another before the moderator verifies. Once an Organizer withdrew an
earlier request, ``verify_organizer`` needs the number of the request the
moderator read (``reviewed_request``, its row id, shown on the request's
admin page), and a number that is not the open request's is always
refused. Nothing is written on a refusal. An Organizer that never
withdrew one needs no number. Made-up data only.
"""

from typing import Any

import pytest
from django.contrib.auth.models import Group
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import (
    EvidenceLevel,
    MemberRole,
    Organizer,
    OrganizerVerificationRequest,
)
from apps.clubs.self_service import withdraw_verification_request
from apps.clubs.services import VerificationEvidenceRefused, verify_organizer
from apps.clubs.tests.factories import (
    OrganizerMemberFactory,
    verification_request,
    verify_login_address,
)
from apps.matches.permissions import MODERATOR_GROUP

pytestmark = pytest.mark.django_db

NUMBER_NEEDED = (
    "This organizer withdrew an earlier request. Read the open request and "
    "give its request number."
)
NUMBER_WRONG = (
    "The open request is not the one with this request number. Read the open "
    "request again."
)
NUMBER_PROBLEM = (
    "Give the request number as a whole number, as the request's page shows "
    "it, or leave it empty."
)


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _swapped() -> tuple[OrganizerVerificationRequest, OrganizerVerificationRequest]:
    """The request a moderator read, withdrawn, and the one sent after it,
    which meets basic evidence too."""
    read = verification_request(website="https://example.com/made-up-read")
    admin = verify_login_address(UserFactory.create())
    OrganizerMemberFactory.create(
        organizer=read.organizer, account=admin, role=MemberRole.ADMIN
    )
    withdraw_verification_request(read.organizer_id, actor=admin)
    unread = verification_request(
        read.organizer, website="https://example.org/made-up-unread"
    )
    return read, unread


def _verify(organizer: Organizer, **kwargs: Any) -> Organizer:
    return verify_organizer(
        Organizer.objects.get(pk=organizer.pk),
        actor=_moderator(),
        evidence_level=EvidenceLevel.BASIC,
        **kwargs,
    )


def _assert_untouched(unread: OrganizerVerificationRequest) -> None:
    unread.refresh_from_db()
    assert unread.closed_at is None
    assert unread.accepted_evidence_level == ""
    assert not Organizer.objects.get(pk=unread.organizer_id).is_verified
    assert not AuditEvent.objects.filter(action=AuditAction.ORGANIZER_VERIFY).exists()
    assert [event.target_object_id for event in _closes()] != [str(unread.pk)]
    assert len(_closes()) == 1


def _closes() -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CLOSE
        ).order_by("pk")
    )


def _assert_verified_on(request: OrganizerVerificationRequest) -> None:
    request.refresh_from_db()
    assert Organizer.objects.get(pk=request.organizer_id).is_verified
    assert request.closed_at is not None
    assert request.accepted_evidence_level == EvidenceLevel.BASIC
    last = _closes()[-1]
    assert last.target_object_id == str(request.pk)
    assert last.after is not None
    assert last.after["rule"] == "verified"


# The service


def test_after_a_withdrawal_a_verify_without_a_number_is_refused() -> None:
    _, unread = _swapped()

    with pytest.raises(VerificationEvidenceRefused) as refused:
        _verify(unread.organizer)

    assert str(refused.value) == NUMBER_NEEDED
    _assert_untouched(unread)


def test_the_withdrawn_requests_number_is_refused() -> None:
    read, unread = _swapped()

    with pytest.raises(VerificationEvidenceRefused) as refused:
        _verify(unread.organizer, reviewed_request=read.pk)

    assert str(refused.value) == NUMBER_WRONG
    _assert_untouched(unread)


def test_the_open_requests_number_verifies_on_it() -> None:
    _, unread = _swapped()

    _verify(unread.organizer, reviewed_request=unread.pk)

    _assert_verified_on(unread)


def test_without_a_withdrawal_no_number_is_needed() -> None:
    request = verification_request()

    _verify(request.organizer)

    _assert_verified_on(request)


def test_without_a_withdrawal_a_wrong_number_is_still_refused() -> None:
    request = verification_request()
    other = verification_request()

    with pytest.raises(VerificationEvidenceRefused) as refused:
        _verify(request.organizer, reviewed_request=other.pk)

    assert str(refused.value) == NUMBER_WRONG
    assert not Organizer.objects.get(pk=request.organizer_id).is_verified


# The admin action


def _act(organizer: Organizer, **data: str) -> list[str]:
    client = Client()
    client.force_login(_moderator())
    response = client.post(
        reverse("admin:clubs_organizer_changelist"),
        {
            "action": "verify_selected",
            "_selected_action": [str(organizer.pk)],
            "reason": "Made-up reason: checked the listing.",
            "evidence_level": "basic",
            **data,
        },
        follow=True,
    )
    assert response.status_code == 200
    return [str(message) for message in get_messages(response.wsgi_request)]


def test_the_action_without_a_number_is_refused_after_a_withdrawal() -> None:
    _, unread = _swapped()

    messages = _act(unread.organizer)

    code = unread.organizer.public_code
    assert messages == [f"{code} was not verified: {NUMBER_NEEDED}"]
    _assert_untouched(unread)


def test_the_action_refuses_the_withdrawn_requests_number() -> None:
    read, unread = _swapped()

    messages = _act(unread.organizer, request_number=str(read.pk))

    code = unread.organizer.public_code
    assert messages == [f"{code} was not verified: {NUMBER_WRONG}"]
    _assert_untouched(unread)


def test_the_action_verifies_on_the_open_requests_number() -> None:
    _, unread = _swapped()

    messages = _act(unread.organizer, request_number=f" {unread.pk} ")

    assert messages == ["1 organizer(s) verified."]
    _assert_verified_on(unread)


@pytest.mark.parametrize("number", ["abc", "-1", "1.0", "\u0663", "1 2", "9" * 30])
def test_the_action_warns_on_an_unusable_number_and_verifies_nothing(
    number: str,
) -> None:
    _, unread = _swapped()

    messages = _act(unread.organizer, request_number=number)

    assert messages == [NUMBER_PROBLEM]
    _assert_untouched(unread)


def test_the_largest_number_that_fits_is_refused_not_an_error() -> None:
    _, unread = _swapped()

    messages = _act(unread.organizer, request_number="9" * 19)

    code = unread.organizer.public_code
    assert messages == [f"{code} was not verified: {NUMBER_WRONG}"]
    _assert_untouched(unread)


def test_the_action_needs_no_number_without_a_withdrawal() -> None:
    request = verification_request()

    messages = _act(request.organizer)

    assert messages == ["1 organizer(s) verified."]
    _assert_verified_on(request)
