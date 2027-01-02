"""Flags that come while a Re-review for an added admin is open reach the
moderators (#977, ADR 0184).

Someone who took over an admin's Account can add an admin first. That opens
a Re-review, and the unusual submission flags that follow used to reach
nobody while it was open. They now give one more email, which names both
causes, and the count is stored on the open Re-review. Made-up data only.
"""

import pytest

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs import tasks
from apps.clubs.models import (
    MemberRole,
    Organizer,
    OrganizerRereview,
    RereviewTrigger,
)
from apps.clubs.self_service import accept_invite, invite_member
from apps.clubs.tests.factories import (
    OrganizerMemberFactory,
    verified_organizer,
    verify_login_address,
)
from apps.clubs.tests.review_email_builders import moderator, review_emails, told
from apps.emails.models import QueuedEmail
from apps.events.tests.factories import EventFactory
from apps.matches.models import FlagReason, FlagRule, MatchFlag
from apps.matches.tests.factories import MatchFactory
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


def _add_an_admin(organizer: Organizer) -> None:
    """Through the real invite, which opens the Re-review."""
    admin: User = verify_login_address(UserFactory.create())
    OrganizerMemberFactory.create(
        organizer=organizer, account=admin, role=MemberRole.ADMIN
    )
    invitee: User = verify_login_address(UserFactory.create())
    PlayerFactory.create(account=invitee)
    invite_member(organizer.pk, actor=admin, email=invitee.email, role=MemberRole.ADMIN)
    body = QueuedEmail.objects.filter(to=invitee.email).latest("pk").body
    accept_invite(
        body.split("/organizer/invites/")[1].split()[0],
        actor=invitee,
    )


def _flag_matches(organizer: Organizer, count: int) -> None:
    event = EventFactory.create(organizer=organizer)
    for _ in range(count):
        MatchFlag.objects.create(
            match=MatchFactory.create(event=event),
            reason=FlagReason.UNUSUAL_SUBMISSION,
            rule=FlagRule.LARGE_BATCH,
        )


def _bodies(index: int) -> tuple[str, str]:
    row = review_emails()[index]
    return row.body, row.html


def test_flags_after_the_first_email_give_one_more_with_both_causes() -> None:
    account = moderator()
    organizer = verified_organizer()
    _add_an_admin(organizer)
    tasks.open_unusual_reviews()
    assert told() == [account.email]

    _flag_matches(organizer, 3)
    tasks.open_unusual_reviews()

    assert told() == [account.email, account.email]
    for text in _bodies(1):
        assert "an admin was added to it" in text
        assert "3 unusual submission flags" in text
    [rereview] = OrganizerRereview.objects.all()
    assert rereview.trigger == RereviewTrigger.ADMIN_ADDED
    assert rereview.flag_count == 3
    assert rereview.is_open

    _flag_matches(organizer, 3)
    tasks.open_unusual_reviews()

    assert len(told()) == 2


def test_flags_before_the_first_email_give_one_email_with_both_causes() -> None:
    account = moderator()
    organizer = verified_organizer()
    _add_an_admin(organizer)
    _flag_matches(organizer, 3)

    tasks.open_unusual_reviews()
    tasks.open_unusual_reviews()

    assert told() == [account.email]
    for text in _bodies(0):
        assert "an admin was added to it" in text
        assert "3 unusual submission flags" in text


def test_flags_under_the_threshold_send_no_more() -> None:
    account = moderator()
    organizer = verified_organizer()
    _add_an_admin(organizer)
    tasks.open_unusual_reviews()

    _flag_matches(organizer, 2)
    tasks.open_unusual_reviews()

    assert told() == [account.email]
    assert OrganizerRereview.objects.get().flag_count is None
