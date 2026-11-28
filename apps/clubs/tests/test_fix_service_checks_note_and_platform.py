"""``request_verification`` checks the note and platform name as the
schema does (#372 review): trimmed, within their length, and with no
control characters (a note may have line breaks and tabs). Made-up data
only."""

import pytest
from allauth.account.models import EmailAddress

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.clubs.models import MemberRole, OrganizerVerificationRequest
from apps.clubs.self_service import InvalidRequestForm, request_verification
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    request_form,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


def _admin_of(organizer: object) -> User:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    enroll_totp(account)
    PlayerFactory.create(account=account)
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )
    return account


@pytest.mark.parametrize(
    "changes",
    [
        {"note": "Made-up\x00note"},
        {"note": "Made-up\x07note"},
        {"note": " Made-up padded note "},
        {"submission_method": "platform", "platform_name": "Made-up\x07App"},
        {"submission_method": "platform", "platform_name": "Made-up\nApp"},
        {"submission_method": "platform", "platform_name": " Made-up App "},
    ],
)
def test_the_service_refuses_what_the_schema_refuses(changes: dict[str, str]) -> None:
    organizer = OrganizerFactory.create()
    admin = _admin_of(organizer)

    with pytest.raises(InvalidRequestForm):
        request_verification(organizer.pk, actor=admin, form=request_form(**changes))

    assert not OrganizerVerificationRequest.objects.exists()


def test_a_note_keeps_its_line_breaks_and_tabs() -> None:
    organizer = OrganizerFactory.create()
    admin = _admin_of(organizer)

    made = request_verification(
        organizer.pk, actor=admin, form=request_form(note="Made-up\nnote\twith tab")
    )

    assert made.note == "Made-up\nnote\twith tab"
