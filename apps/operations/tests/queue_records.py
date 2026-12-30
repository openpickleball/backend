"""Made-up items of each review queue (#814)."""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Final

from django.db.models import Model

from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import (
    OrganizerReport,
    OrganizerReportReason,
    OrganizerRereview,
    OrganizerVerificationQuestion,
    RereviewTrigger,
)
from apps.clubs.tests.factories import (
    ClubPictureReportFactory,
    ClubReportFactory,
    OrganizerFactory,
    OrganizerVerificationRequestFactory,
)
from apps.operations import registry
from apps.operations.collectors import (
    QUESTIONS_OVERDUE,
    QUEUE_CLOSED,
    QUEUE_OLDEST,
    QUEUE_WAITING,
)
from apps.operations.models import DailySample, Sample
from apps.operations.review_queues import QUEUES, ReviewQueue
from apps.operations.services import take_samples
from apps.operations.tests.registering import restored_registry
from apps.partners.models import ApplicationReview
from apps.partners.tests.factories import PartnerApplicationFactory
from apps.players.models import PictureReport, PictureReportReason
from apps.players.tests.factories import PlayerFactory

QUEUE: Final = {queue.slug: queue for queue in QUEUES}

_MAKERS: Final[dict[str, Callable[[], Any]]] = {
    "verification_requests": OrganizerVerificationRequestFactory.create,
    "moderator_questions": lambda: OrganizerVerificationQuestion.objects.create(
        request=OrganizerVerificationRequestFactory.create(), note="Made up"
    ),
    "rereviews": lambda: OrganizerRereview.objects.create(
        organizer=OrganizerFactory.create(), trigger=RereviewTrigger.ADMIN_ADDED
    ),
    "app_reviews": lambda: ApplicationReview.objects.create(
        application=PartnerApplicationFactory.create(), flag_count=3
    ),
    "organizer_reports": lambda: OrganizerReport.objects.create(
        organizer=OrganizerFactory.create(),
        reporter=UserFactory.create(),
        reason=OrganizerReportReason.OTHER,
    ),
    "picture_reports": lambda: PictureReport.objects.create(
        player=PlayerFactory.create(),
        reporter=UserFactory.create(),
        reason=PictureReportReason.OTHER,
        picture_version="0" * 32,
    ),
    "club_reports": ClubReportFactory.create,
    "club_picture_reports": ClubPictureReportFactory.create,
}


def make_item(slug: str, opened: datetime, closed: datetime | None = None) -> Model:
    """One item of the queue, with the times that it was opened and closed."""
    queue: ReviewQueue = QUEUE[slug]
    item: Model = _MAKERS[slug]()
    times: dict[str, Any] = {queue.opened: opened, queue.closed: closed}
    if slug == "app_reviews" and closed:
        times["close_rule"] = "moderator"
    type(item)._default_manager.filter(pk=item.pk).update(**times)
    return item


def store_empty_queues(now: datetime) -> None:
    """The samples of a time at which nothing waited in any queue."""
    hourly = [*QUEUE_WAITING.values(), *QUEUE_OLDEST.values(), QUESTIONS_OVERDUE]
    for metric in hourly:
        Sample.objects.create(metric=metric.name, at=now, value=0)
    zeros = dict.fromkeys(("minimum", "average", "maximum", "last", "total"), 0)
    for metric in QUEUE_CLOSED.values():
        DailySample.objects.create(
            metric=metric.name, day=now.astimezone(UTC).date(), samples=1, **zeros
        )


def sample_the_queues() -> None:
    """Run the collectors of the review queues for real, and no other."""
    slugs = tuple(f"{slug}_" for slug in QUEUE)
    with restored_registry():
        registry._collectors[:] = [
            one
            for one in registry.collectors()
            if one.metrics[0].name.startswith(slugs)
        ]
        take_samples()
