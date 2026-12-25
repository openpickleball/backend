"""The admin shows the service's fixed reason when a moderator may not
review an application (issue #29), by client id, never the name.
Made-up data only.
"""

from typing import TYPE_CHECKING

import pytest
from django.contrib.auth.models import Group
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.matches.permissions import MODERATOR_GROUP
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import review_versions, reviewable_application

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

CHANGELIST = "admin:partners_partnerapplication_changelist"
NAME = "Made-up Zqxj Refusal App"
SAME_MODERATOR = "A platform needs a second approval from a different moderator."
CONFLICT = (
    "The owner of an application, or a member of its organizer, cannot review it."
)


def _moderator() -> "_User":
    account: _User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _approve(account: "_User", application: PartnerApplication) -> list[str]:
    client = Client()
    client.force_login(account)
    response = client.post(
        reverse(CHANGELIST),
        {
            "action": "approve_selected",
            "_selected_action": [str(application.pk)],
            "reason": "Made-up review reason.",
            "scope_set": "submitter",
            **review_versions([application]),
        },
        follow=True,
    )
    assert response.status_code == 200
    return [str(message) for message in get_messages(response.wsgi_request)]


def test_the_same_moderator_sees_why() -> None:
    application = reviewable_application(name=NAME)
    moderator = _moderator()
    _approve(moderator, application)

    messages = _approve(moderator, application)

    assert messages == [f"{application.client_id} was not changed: {SAME_MODERATOR}"]


def test_a_member_sees_why() -> None:
    application = reviewable_application(organizer=verified_organizer(), name=NAME)
    moderator = _moderator()
    OrganizerMemberFactory.create(organizer=application.organizer, account=moderator)

    messages = _approve(moderator, application)

    assert messages == [f"{application.client_id} was not changed: {CONFLICT}"]
    assert all(NAME not in message for message in messages)
