"""The request update records the check states it resets (#394).

A new website or new event links reset ``domain_check`` and
``listing_check``. The change event records that reset as the two states
before and after, and never a value of the website or the links. When
the states were already ``not_run``, nothing about them is recorded.
Made-up data only.
"""

from typing import Any
from unittest import mock

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth.models import Group

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs import tasks
from apps.clubs.models import CheckState, MemberRole, OrganizerVerificationRequest
from apps.clubs.self_service import update_verification_request
from apps.clubs.tests.factories import (
    OrganizerMemberFactory,
    request_form,
    verification_request,
)
from apps.clubs.verification_questions import ask_question
from apps.matches.permissions import MODERATOR_GROUP

pytestmark = pytest.mark.django_db

NEW_WEBSITE = "https://example.net/made-up-new"


def _admin(request: OrganizerVerificationRequest) -> User:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    OrganizerMemberFactory.create(
        organizer=request.organizer, account=account, role=MemberRole.ADMIN
    )
    return account


def _asked(**fields: Any) -> tuple[OrganizerVerificationRequest, User]:
    request = verification_request(**fields)
    moderator: User = UserFactory.create(is_staff=True)
    moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    ask_question(request, actor=moderator, note="Made-up question.")
    return request, _admin(request)


def _update(request: OrganizerVerificationRequest, admin: User) -> AuditEvent:
    form = request_form(
        website=NEW_WEBSITE,
        club_codes=tuple(request.club_codes),
        note=request.note,
    )
    with mock.patch.object(tasks.run_verification_checks, "delay"):
        update_verification_request(request.organizer_id, actor=admin, form=form)
    event: AuditEvent = AuditEvent.objects.get(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHANGE
    )
    return event


def test_a_reset_of_passed_checks_is_recorded_as_states_only() -> None:
    request, admin = _asked(
        domain_check=CheckState.PASSED, listing_check=CheckState.FAILED
    )

    event = _update(request, admin)

    assert event.before == {"domain_check": "passed", "listing_check": "failed"}
    assert event.after == {
        "fields": ["website"],
        "question": "answered",
        "domain_check": "not_run",
        "listing_check": "not_run",
    }
    assert NEW_WEBSITE not in str(event.before) + str(event.after)
    assert "example" not in str(event.before) + str(event.after)


def test_states_already_not_run_record_no_reset() -> None:
    request, admin = _asked()

    event = _update(request, admin)

    assert event.before in (None, {})
    assert event.after == {"fields": ["website"], "question": "answered"}
