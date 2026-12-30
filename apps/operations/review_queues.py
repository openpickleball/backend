"""The queues that moderators work through (#814, ADR 0165).

``QUEUES`` lists them. ``apps.operations.collectors`` stores how many items
wait in each one, how old the oldest is, and how long the closed ones took.
The Activity tab shows those numbers. Only counts and times are read here,
never who sent an item, who closed it, or what it is about (OD3).

Its models load inside the functions, because ``collectors.py`` reads the
list in every process.
"""

import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

from django.apps import apps
from django.conf import settings
from django.db.models import Count, Min, QuerySet

from apps.operations.thresholds import LEAST_CLOSED

# How far back the closed items go.
CLOSED_WITHIN: Final = timedelta(days=30)


@dataclass(frozen=True, slots=True)
class ReviewQueue:
    # Part of the names of its metrics, so never change it.
    slug: str
    title: str
    # The permission that guards the admin list its items are in (OD26).
    seen_by: str
    model: str
    # The field that says when an item was opened, and when it was closed.
    opened: str
    closed: str
    # The name of the address of that list. It takes ``?open=yes``.
    changelist: str
    # What else must have no time yet for an item to wait.
    also_open: str = ""


QUEUES: Final = (
    ReviewQueue(
        slug="verification_requests",
        title="Verification requests",
        seen_by="clubs.view_organizerverificationrequest",
        model="clubs.OrganizerVerificationRequest",
        opened="created_at",
        closed="closed_at",
        changelist="admin:clubs_organizerverificationrequest_changelist",
    ),
    # A question has no list of its own. It is on the page of its request, and
    # waits for the Organizer only while that request is open.
    ReviewQueue(
        slug="moderator_questions",
        title="Moderator Questions",
        seen_by="clubs.view_organizerverificationrequest",
        model="clubs.OrganizerVerificationQuestion",
        opened="asked_at",
        closed="answered_at",
        changelist="admin:clubs_organizerverificationrequest_changelist",
        also_open="request__closed_at",
    ),
    ReviewQueue(
        slug="rereviews",
        title="Re-reviews",
        seen_by="clubs.view_organizerrereview",
        model="clubs.OrganizerRereview",
        opened="opened_at",
        closed="closed_at",
        changelist="admin:clubs_organizerrereview_changelist",
    ),
    ReviewQueue(
        slug="app_reviews",
        title="App reviews",
        seen_by="partners.view_applicationreview",
        model="partners.ApplicationReview",
        opened="opened_at",
        closed="closed_at",
        changelist="admin:partners_applicationreview_changelist",
    ),
    ReviewQueue(
        slug="organizer_reports",
        title="Organizer reports",
        seen_by="clubs.view_organizerreport",
        model="clubs.OrganizerReport",
        opened="created_at",
        closed="closed_at",
        changelist="admin:clubs_organizerreport_changelist",
    ),
    ReviewQueue(
        slug="picture_reports",
        title="Picture reports",
        seen_by="players.view_picturereport",
        model="players.PictureReport",
        opened="created_at",
        closed="closed_at",
        changelist="admin:players_picturereport_changelist",
    ),
    ReviewQueue(
        slug="club_reports",
        title="Club reports",
        seen_by="clubs.view_clubreport",
        model="clubs.ClubReport",
        opened="created_at",
        closed="closed_at",
        changelist="admin:clubs_clubreport_changelist",
    ),
    ReviewQueue(
        slug="club_picture_reports",
        title="Club picture reports",
        seen_by="clubs.view_clubpicturereport",
        model="clubs.ClubPictureReport",
        opened="created_at",
        closed="closed_at",
        changelist="admin:clubs_clubpicturereport_changelist",
    ),
)

# The queue whose items have a time limit.
MODERATOR_QUESTIONS: Final = next(q for q in QUEUES if q.slug == "moderator_questions")


def _items(queue: ReviewQueue) -> QuerySet[Any]:
    items: QuerySet[Any] = apps.get_model(queue.model)._default_manager.order_by()
    return items


def _waiting(queue: ReviewQueue) -> QuerySet[Any]:
    fields = [field for field in (queue.closed, queue.also_open) if field]
    return _items(queue).filter(**{f"{field}__isnull": True for field in fields})


def waiting_and_oldest(queue: ReviewQueue, now: datetime) -> tuple[int, float]:
    """How many items wait, and for how many seconds the oldest has. With none
    waiting, that is 0."""
    found = _waiting(queue).aggregate(count=Count("*"), oldest=Min(queue.opened))
    oldest: datetime | None = found["oldest"]
    age = 0.0 if oldest is None else max(0.0, (now - oldest).total_seconds())
    return found["count"], age


def overdue_questions(now: datetime) -> int:
    """Waiting questions past ``ORGANIZER_VERIFICATION_REQUEST_DAYS``: the daily
    task closes their requests on its next run."""
    limit = timedelta(days=settings.ORGANIZER_VERIFICATION_REQUEST_DAYS)
    return _waiting(MODERATOR_QUESTIONS).filter(asked_at__lte=now - limit).count()


def closed_count_and_median(
    queue: ReviewQueue, now: datetime
) -> tuple[int, float | None]:
    """How many items were closed in the past 30 days, and the median of the
    seconds that each was open. No median for fewer than ``LEAST_CLOSED``."""
    times = _items(queue).filter(
        **{f"{queue.closed}__gt": now - CLOSED_WITHIN, f"{queue.closed}__lte": now}
    )
    took = [
        max(0.0, (closed - opened).total_seconds())
        for opened, closed in times.values_list(queue.opened, queue.closed)
    ]
    median = statistics.median(took) if len(took) >= LEAST_CLOSED else None
    return len(took), median
