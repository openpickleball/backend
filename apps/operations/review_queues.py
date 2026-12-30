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
from enum import StrEnum, auto
from typing import TYPE_CHECKING, Any, Final

from django.apps import apps
from django.conf import settings
from django.db.models import Count, Min, QuerySet

from apps.operations.thresholds import LEAST_CLOSED

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

# How far back the closed items go.
CLOSED_WITHIN: Final = timedelta(days=30)


class QueueChart(StrEnum):
    """The chart that a queue's line is in. One has room for six lines."""

    # What OPEN checks, and what people report.
    REVIEWS = auto()
    REPORTS = auto()


class OwnTie(StrEnum):
    """What a viewer may have that a report can be about. The value ends the
    sentence that says why a queue is not shown."""

    ORGANIZER = "you are a member of an Organizer"
    CLUB = "you are an admin of a Club"
    PICTURE = "you have a profile picture"


@dataclass(frozen=True, slots=True)
class ReviewQueue:
    # Part of the names of its metrics, so never change it.
    slug: str
    title: str
    # The permission that guards the admin list its items are in (OD26).
    seen_by: str
    model: str
    chart: QueueChart
    # The field that says when an item was opened, and when it was closed.
    opened: str
    closed: str
    # The name of the address of that list. It takes ``?open=yes``.
    changelist: str
    # What else must have no time yet for an item to wait.
    also_open: str = ""
    # Its admin list leaves out the reports about the viewer, with no exception
    # for superusers. So a number would tell them that there is one. A viewer
    # with this tie gets no number of the queue at all.
    hidden_by: OwnTie | None = None


QUEUES: Final = (
    ReviewQueue(
        slug="verification_requests",
        title="Verification requests",
        seen_by="clubs.view_organizerverificationrequest",
        model="clubs.OrganizerVerificationRequest",
        chart=QueueChart.REVIEWS,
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
        chart=QueueChart.REVIEWS,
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
        chart=QueueChart.REVIEWS,
        opened="opened_at",
        closed="closed_at",
        changelist="admin:clubs_organizerrereview_changelist",
    ),
    ReviewQueue(
        slug="app_reviews",
        title="App reviews",
        seen_by="partners.view_applicationreview",
        model="partners.ApplicationReview",
        chart=QueueChart.REVIEWS,
        opened="opened_at",
        closed="closed_at",
        changelist="admin:partners_applicationreview_changelist",
    ),
    ReviewQueue(
        slug="organizer_reports",
        title="Organizer reports",
        seen_by="clubs.view_organizerreport",
        model="clubs.OrganizerReport",
        chart=QueueChart.REPORTS,
        opened="created_at",
        closed="closed_at",
        changelist="admin:clubs_organizerreport_changelist",
        hidden_by=OwnTie.ORGANIZER,
    ),
    ReviewQueue(
        slug="picture_reports",
        title="Picture reports",
        seen_by="players.view_picturereport",
        model="players.PictureReport",
        chart=QueueChart.REPORTS,
        opened="created_at",
        closed="closed_at",
        changelist="admin:players_picturereport_changelist",
        hidden_by=OwnTie.PICTURE,
    ),
    ReviewQueue(
        slug="club_reports",
        title="Club reports",
        seen_by="clubs.view_clubreport",
        model="clubs.ClubReport",
        chart=QueueChart.REPORTS,
        opened="created_at",
        closed="closed_at",
        changelist="admin:clubs_clubreport_changelist",
        hidden_by=OwnTie.CLUB,
    ),
    ReviewQueue(
        slug="club_picture_reports",
        title="Club picture reports",
        seen_by="clubs.view_clubpicturereport",
        model="clubs.ClubPictureReport",
        chart=QueueChart.REPORTS,
        opened="created_at",
        closed="closed_at",
        changelist="admin:clubs_clubpicturereport_changelist",
        hidden_by=OwnTie.CLUB,
    ),
)

# The queue whose items have a time limit.
MODERATOR_QUESTIONS: Final = next(q for q in QUEUES if q.slug == "moderator_questions")


def own_ties(user: "_User") -> frozenset[OwnTie]:
    """The viewer's own ties. Never ask whether a report exists: that is what a
    hidden queue must not tell."""

    def has(model: str, **fields: Any) -> bool:
        rows = apps.get_model(model)._default_manager.filter(
            account_id=user.pk, **fields
        )
        return bool(rows.exists())

    found = {
        OwnTie.ORGANIZER: has("clubs.OrganizerMember"),
        OwnTie.CLUB: has("clubs.ClubRole"),
        OwnTie.PICTURE: has("players.Player", picture_key__gt=""),
    }
    return frozenset(tie for tie, is_there in found.items() if is_there)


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
