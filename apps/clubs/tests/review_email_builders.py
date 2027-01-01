"""Builders for the tests of the moderators' review emails (#977).

Made-up data only.
"""

from datetime import datetime
from typing import Any

from django.contrib.auth.models import Group

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Organizer, OrganizerRereview, RereviewTrigger
from apps.clubs.review_emails import REVIEW_OPENED
from apps.clubs.tests.factories import verified_organizer, verify_login_address
from apps.emails.models import QueuedEmail
from apps.matches.permissions import MODERATOR_GROUP
from apps.matches.tests.factories import direct_application
from apps.partners.models import ApplicationReview


def moderator(*, verified: bool = True, **kwargs: Any) -> User:
    """A staff Account in the Moderator group with TOTP and a verified
    login address."""
    account: User = UserFactory.create(is_staff=True, **kwargs)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    if verified:
        verify_login_address(account)
    return account


def open_rereview_row(
    organizer: Organizer | None = None,
    *,
    flag_count: int | None = 3,
    opened_at: datetime | None = None,
) -> OrganizerRereview:
    """An open Re-review: ``admin_added`` when ``flag_count`` is None."""
    review = OrganizerRereview.objects.create(
        organizer=organizer or verified_organizer(),
        trigger=(
            RereviewTrigger.ADMIN_ADDED
            if flag_count is None
            else RereviewTrigger.UNUSUAL_FLAGS
        ),
        flag_count=flag_count,
    )
    if opened_at is not None:
        OrganizerRereview.objects.filter(pk=review.pk).update(opened_at=opened_at)
        review.refresh_from_db()
    return review


def open_app_review_row(
    *, flag_count: int = 3, opened_at: datetime | None = None, **kwargs: Any
) -> ApplicationReview:
    """An open app review of a new application with direct authority."""
    review = ApplicationReview.objects.create(
        application=direct_application(**kwargs), flag_count=flag_count
    )
    if opened_at is not None:
        ApplicationReview.objects.filter(pk=review.pk).update(opened_at=opened_at)
        review.refresh_from_db()
    return review


def review_emails() -> list[QueuedEmail]:
    """The review emails in the outbox, in the order they were queued."""
    return list(QueuedEmail.objects.filter(template=REVIEW_OPENED).order_by("pk"))


def told() -> list[str]:
    """The addresses of the review emails in the outbox, sorted."""
    return sorted(row.to for row in review_emails())
