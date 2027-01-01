"""The email to moderators when a review opens (#977, ADR 0184).

A review here is an Organizer's Re-review (``apps.clubs.rereviews``) or a
Partner Application's app review (``apps.partners.reviews``). Opening one
sends nothing. ``tell_moderators``, the last step of the 15 minute
``open_unusual_reviews`` task, queues the emails of each open review that
has none yet, whatever opened it, and sets ``moderators_told_at`` on the
review in the same transaction. So a failure is tried again at the next
check, a killed worker loses nothing, and a review closed before the check
sends nothing.

A review that stays open is told once, however many flags come later. The
one exception is a Re-review that an added admin opened: when flags reach
the threshold after that email, moderators are told once more, with both
causes, and ``flags_told_at`` is set. Flags found before the first email
give one email with both causes, which sets both fields.

Who gets it: each active staff Account that can sign in to the admin
(``has_admin_method``), may open the list the review is in, has a verified
login address, and may act on this review by the services' own rules
(``may_close``, ``may_review_application``), which leave out the members of
the Organizer under review, the application's owner, and the members of its
owning Organizer. Nobody else is told: no Organizer, no partner, no
notification, and no webhook event.

Moderators are told at most ``REVIEWS_TOLD_A_DAY`` times on a UTC day, a
second telling about one review included. At most
``ADDED_ADMINS_TOLD_A_DAY`` of them are about a review with no flags, which
only an added admin opened, so these cannot hold a review with flags back
until the next day. The others wait for a later day and are never dropped.
Reviews with flags go first, then the rest, each oldest first. The emails
count toward the daily email budget and never wait for it. Two runs at once
can pass the bound by a few, and never tell of one review twice.

A review that no moderator can be emailed about stays as it is, does not
use the bound, and does not stop the others. That, and reviews past the
bound, each log one ERROR on a UTC day, with the count only.

Locks: one review row at a time, and nothing else, as ``clear_rereview``
does. The Organizer, the application, and the Accounts are read without a
lock: someone added to the Organizer in the same moment can still be told.

The email holds the Organizer's OPEN Code, or "a partner application", why
the review opened, the flag count, and the time it opened. It never holds a name, a
``client_id``, or a link, and never says where the admin is. A log line
holds a row id, an error class, or a count, never an address, a name, or a
code.
"""

import logging
from datetime import UTC, datetime, timedelta
from enum import Enum, auto
from typing import TYPE_CHECKING, Final

from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from redis.exceptions import RedisError

from apps.accounts.addresses import has_verified_login_address
from apps.accounts.deleted import is_deleted_email
from apps.accounts.mfa import has_admin_method
from apps.clubs.models import OrganizerRereview, RereviewTrigger
from apps.clubs.reports import may_close
from apps.emails.rendering import render_email, utc_minute
from apps.emails.services import queue_email
from apps.partners.approval import may_review_application
from apps.partners.models import ApplicationReview

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

logger = logging.getLogger(__name__)

REVIEW_OPENED: Final = "clubs/email/review_opened"

# How many times moderators are told of a review on one UTC day, so a day's
# emails are at most this many for each moderator (ADR 0184).
REVIEWS_TOLD_A_DAY: Final = 10
# How many of them may be about a review that has no flags.
ADDED_ADMINS_TOLD_A_DAY: Final = 5

_VIEW_REREVIEW: Final = "clubs.view_organizerrereview"
_VIEW_APPLICATION_REVIEW: Final = "partners.view_applicationreview"

_DAY: Final = timedelta(days=1)
# Two days, so a flag outlives its UTC day.
_FLAG_TTL_SECONDS: Final = 2 * 24 * 60 * 60

type _Review = OrganizerRereview | ApplicationReview

# The open reviews with something that moderators were not told.
_UNTOLD: Final[dict[type[_Review], Q]] = {
    OrganizerRereview: Q(closed_at__isnull=True)
    & (
        Q(moderators_told_at__isnull=True)
        | Q(
            trigger=RereviewTrigger.ADMIN_ADDED,
            flag_count__isnull=False,
            flags_told_at__isnull=True,
        )
    ),
    ApplicationReview: Q(closed_at__isnull=True, moderators_told_at__isnull=True),
}


class ReviewEmailsFailed(RuntimeError):
    """The emails of some open reviews could not be queued. The message
    gives only the count."""

    def __init__(self, failed: int) -> None:
        self.failed = failed
        super().__init__(f"The emails of {failed} open reviews could not be queued.")


class _Outcome(Enum):
    TOLD = auto()
    # Closed, or told by another run, after the list was read.
    SKIPPED = auto()
    NOBODY = auto()


def render_review_email(
    to: str,
    *,
    organizer_code: str | None,
    trigger: str | None,
    flag_count: int | None,
    opened_at: datetime,
) -> EmailMultiAlternatives:
    """The email to ``to`` about one open review.

    ``organizer_code`` is the Organizer's OPEN Code for a Re-review, and
    None for an app review. ``trigger`` is a Re-review's
    ``RereviewTrigger``, and None for an app review, which only flags open.
    ``flag_count`` is None while an added admin is the only cause.
    """
    return render_email(
        REVIEW_OPENED,
        to,
        {
            "organizer_code": organizer_code,
            "admin_added": trigger == RereviewTrigger.ADMIN_ADDED,
            "flag_count": flag_count,
            "opened_at": utc_minute(opened_at),
        },
    )


def tell_moderators(now: datetime | None = None) -> int:
    """Queue the emails of each open review with something that moderators
    were not told; return how many reviews they were told of.

    One transaction for each review. Safe to run twice. A failure on one
    review queues nothing for it, is logged by row id and class, and the
    run goes on, then raises ``ReviewEmailsFailed`` with how many failed.
    The soft time limit is raised at once.
    """
    now = now or timezone.now()
    all_told, added_told = _told_on_day_of(now)
    left = REVIEWS_TOLD_A_DAY - all_told
    added_left = ADDED_ADMINS_TOLD_A_DAY - added_told
    told = nobody = waiting = failed = 0
    for kind, pk, has_flags in _untold():
        if left <= 0 or (not has_flags and added_left <= 0):
            waiting += 1
            continue
        try:
            outcome = _tell(kind, pk, now)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            failed += 1
            logger.error(
                "Could not queue the emails of %s %s (%s).",
                kind._meta.label,
                pk,
                type(exc).__name__,
            )
            continue
        if outcome is _Outcome.TOLD:
            told += 1
            left -= 1
            if not has_flags:
                added_left -= 1
        elif outcome is _Outcome.NOBODY:
            nobody += 1
    if nobody and _first_today("nobody", now):
        logger.error("Open reviews with no moderator who can be emailed: %d.", nobody)
    if waiting and _first_today("waiting", now):
        logger.error(
            "Open reviews waiting for a later day: %d (moderators are told of "
            "at most %d a day, and of at most %d that only an added admin opened).",
            waiting,
            REVIEWS_TOLD_A_DAY,
            ADDED_ADMINS_TOLD_A_DAY,
        )
    if failed:
        raise ReviewEmailsFailed(failed)
    return told


def _untold() -> list[tuple[type[_Review], int, bool]]:
    """Each open review with something untold, and whether it has flags, in
    the order to tell them: those with flags first, then the oldest first."""
    found: list[tuple[bool, datetime, int, type[_Review]]] = [
        (flag_count is None, opened_at, pk, OrganizerRereview)
        for flag_count, opened_at, pk in OrganizerRereview.objects.filter(
            _UNTOLD[OrganizerRereview]
        ).values_list("flag_count", "opened_at", "pk")
    ]
    found += [
        (False, opened_at, pk, ApplicationReview)
        for opened_at, pk in ApplicationReview.objects.filter(
            _UNTOLD[ApplicationReview]
        ).values_list("opened_at", "pk")
    ]
    found.sort(key=lambda row: row[:3])
    return [(kind, pk, not no_flags) for no_flags, _opened_at, pk, kind in found]


def _told_on_day_of(now: datetime) -> tuple[int, int]:
    """How many times moderators were told on the UTC day of ``now``, closed
    reviews included, and how many of those were about a review with no
    flags then."""
    start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    first = Q(moderators_told_at__gte=start, moderators_told_at__lt=start + _DAY)
    later = Q(flags_told_at__gte=start, flags_told_at__lt=start + _DAY)
    # Both times are the same when one telling named both causes.
    apart = Q(flags_told_at__gt=F("moderators_told_at"))
    rereviews = OrganizerRereview.objects.all()
    added = Q(trigger=RereviewTrigger.ADMIN_ADDED) & (
        Q(flags_told_at__isnull=True) | apart
    )
    every = (
        rereviews.filter(first).count()
        + rereviews.filter(later & apart).count()
        + ApplicationReview.objects.filter(first).count()
    )
    return every, rereviews.filter(first & added).count()


def _tell(kind: type[_Review], pk: int, now: datetime) -> _Outcome:
    with transaction.atomic():
        # Read again under the lock: a run or a moderator can have been first.
        review: _Review | None = (
            kind.objects.select_for_update().filter(_UNTOLD[kind], pk=pk).first()
        )
        if review is None:
            return _Outcome.SKIPPED
        recipients = _recipients(review)
        if not recipients:
            return _Outcome.NOBODY
        code = trigger = None
        if isinstance(review, OrganizerRereview):
            code, trigger = review.organizer.public_code, review.trigger
        for account in recipients:
            message = render_review_email(
                account.email,
                organizer_code=code,
                trigger=trigger,
                flag_count=review.flag_count,
                opened_at=review.opened_at,
            )
            queue_email(message, template=REVIEW_OPENED)
        _mark_told(review, now)
    return _Outcome.TOLD


def _mark_told(review: _Review, now: datetime) -> None:
    """Set each time that this telling covers."""
    fields = []
    if review.moderators_told_at is None:
        review.moderators_told_at = now
        fields.append("moderators_told_at")
    if (
        isinstance(review, OrganizerRereview)
        and review.trigger == RereviewTrigger.ADMIN_ADDED
        and review.flag_count is not None
    ):
        review.flags_told_at = now
        fields.append("flags_told_at")
    review.save(update_fields=fields)


def _recipients(review: _Review) -> "list[_User]":
    """Each Account to email about ``review``. Loaded again for each review,
    so a permission taken away meanwhile counts."""
    staff = get_user_model().objects.filter(is_active=True, is_staff=True)
    return [
        account
        for account in staff.order_by("pk")
        if _may_act(account, review)
        and has_admin_method(account)
        and has_verified_login_address(account)
        and not is_deleted_email(account.email)
    ]


def _may_act(account: "_User", review: _Review) -> bool:
    """Whether ``account`` may open the review's list in the admin and act
    on it, by the rules of the services that close it."""
    if isinstance(review, OrganizerRereview):
        return account.has_perm(_VIEW_REREVIEW) and may_close(
            account, review.organizer_id
        )
    return account.has_perm(_VIEW_APPLICATION_REVIEW) and may_review_application(
        account, review.application
    )


def _first_today(name: str, now: datetime) -> bool:
    """True the first time on the UTC day of ``now``, and when the cache
    cannot say: a repeated line is better than none."""
    day = now.astimezone(UTC).date().isoformat()
    try:
        return bool(cache.add(f"review-emails-{name}:{day}", 1, _FLAG_TTL_SECONDS))
    except (RedisError, OSError) as exc:
        logger.warning("Could not read a review email flag (%s).", type(exc).__name__)
        return True
