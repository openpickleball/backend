"""Reviews for added admins cannot use up the day's tellings (#977, ADR
0184).

Moderators are told of a limited number of reviews on a UTC day. Ten
reviews for added admins used to take all of it, so a review that flags
opened later that day waited until midnight. Made-up data only.
"""

from datetime import UTC, datetime, timedelta

import pytest

from apps.clubs.models import OrganizerRereview
from apps.clubs.review_emails import tell_moderators
from apps.clubs.tests.review_email_builders import (
    moderator,
    open_app_review_row,
    open_rereview_row,
    review_emails,
)

pytestmark = pytest.mark.django_db

NOON = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)


def test_a_flag_review_is_told_on_a_day_with_ten_added_admins() -> None:
    moderator()
    for _ in range(10):
        open_rereview_row(flag_count=None, opened_at=NOON - timedelta(hours=1))
    tell_moderators(NOON)
    flagged = open_rereview_row(flag_count=3, opened_at=NOON + timedelta(hours=1))
    app = open_app_review_row(opened_at=NOON + timedelta(hours=1))

    tell_moderators(NOON + timedelta(hours=2))

    for review in (flagged, app):
        review.refresh_from_db()
        assert review.moderators_told_at == NOON + timedelta(hours=2)


def test_an_added_admin_with_flags_goes_before_one_without() -> None:
    moderator()
    plain = open_rereview_row(flag_count=None, opened_at=NOON - timedelta(hours=9))
    both = open_rereview_row(flag_count=None, opened_at=NOON - timedelta(hours=1))
    OrganizerRereview.objects.filter(pk=both.pk).update(flag_count=3)

    tell_moderators(NOON)

    assert [row.subject for row in review_emails()] == [
        f"Review needed: organizer {both.organizer.public_code}",
        f"Review needed: organizer {plain.organizer.public_code}",
    ]
