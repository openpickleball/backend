"""A moderator for tests of Club moderation (#888). Made-up data only."""

from typing import Any

from django.contrib.auth.models import Group

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.matches.permissions import MODERATOR_GROUP


def moderator(**kwargs: Any) -> User:
    """A staff Account in the real Moderator group, with nothing more."""
    account: User = UserFactory.create(is_staff=True, **kwargs)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account
