"""Who may act on a Partner Application as a moderator, asked without
acting (#977).

``may_review_application`` gives the answer the approval service would: an
active Account with the review permission and MFA that neither owns the
application nor is a member of its owning Organizer. Made-up data only.
"""

import pytest
from django.contrib.auth.models import AnonymousUser, Group

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import MemberRole
from apps.clubs.tests.factories import OrganizerFactory, OrganizerMemberFactory
from apps.matches.permissions import MODERATOR_GROUP
from apps.matches.tests.factories import direct_application
from apps.partners.approval import may_review_application
from apps.partners.models import PartnerApplication

pytestmark = pytest.mark.django_db


def _moderator(**kwargs: object) -> User:
    account: User = UserFactory.create(is_staff=True, **kwargs)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def test_a_moderator_with_no_tie_may() -> None:
    assert may_review_application(_moderator(), direct_application())


def test_nobody_else_may() -> None:
    application = direct_application()
    stale = _moderator()
    User.objects.filter(pk=stale.pk).update(is_active=False)

    assert not may_review_application(UserFactory.create(mfa=True), application)
    assert not may_review_application(_moderator(mfa=False), application)
    # The stored row counts, not the instance's.
    assert not may_review_application(stale, application)
    assert not may_review_application(AnonymousUser(), application)


def test_its_owner_may_not() -> None:
    owner = _moderator()
    application = direct_application()
    PartnerApplication.objects.filter(pk=application.pk).update(user=owner)
    application.refresh_from_db()

    assert not may_review_application(owner, application)


@pytest.mark.parametrize("role", MemberRole.values)
def test_a_member_of_its_owning_organizer_may_not(role: str) -> None:
    member = _moderator()
    organizer = OrganizerFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member, role=role)
    application = direct_application()
    PartnerApplication.objects.filter(pk=application.pk).update(organizer=organizer)
    application.refresh_from_db()

    assert not may_review_application(member, application)
