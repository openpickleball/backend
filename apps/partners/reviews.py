"""App reviews: applications whose direct matches gathered unusual flags
(#560, ADR 0128).

An app review puts a Partner Application approved for direct submission
back in the moderators' queue. It is the Organizer Re-review's counterpart
(``apps.clubs.rereviews``). The 15 minute check (``open_flag_reviews``, run
by ``apps.clubs.tasks.open_unusual_reviews``, #977) counts
the signal flags (``SIGNAL_FLAG_REASONS``, leaving out ``first_matches``, a
trial marker) on the application's direct matches and opens one at
``PARTNER_REVIEW_FLAG_COUNT``. Each flag counts, so two flags on one match
count twice, and a flag on a voided match counts. Flags on its Event
matches do not: they count toward the Organizer's Re-review.

Only an application with direct authority
(``apps.matches.permissions.has_direct_authority``) gets one. A suspension
leaves an open review as it is and opens none. At most one is open per
application (checked under the application's lock, with a partial unique
constraint behind it).

A moderator clears one with a reason
(``apps.partners.approval.clear_application_review``, rule ``moderator``).
The approval service closes the open one in the same transaction when it
revokes the application (``application_revoked``) or ends its direct
approval (``direct_approval_ended``), through ``close_open_reviews``. Each
open and close records one Audit Event with the review as target:
``application_review.open`` (no actor, ``after`` with the ``client_id``
and the flag count) and ``application_review.close`` (the moderator and
the reason, ``before`` and ``after`` with only ``closed_at`` and
``close_rule``). Neither holds the application's name. A review changes
nothing else: no application, Match, flag, or rating field, and no
authority. Opening one sends nothing. The same check then emails the
moderators who may act on it, once (``apps.clubs.review_emails``, ADR
0184). There is no webhook event, and the partner is never told.

Lock order, everywhere: the application row ``FOR UPDATE``, then the
review row. Nothing here locks a Match or a Player, so it adds no lock
cycle with ``apps.matches.services.hold_direct_authority``, which takes
the application row last. A flag that commits between the count and the
open is not seen; the next run counts it.

This module must not import ``apps.partners.approval``, which imports it.
"""

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import DatabaseError, transaction
from django.db.models import Max
from django.utils import timezone

from apps.audit.models import AuditAction
from apps.audit.services import record_event, snapshot
from apps.partners.models import ApplicationReview, PartnerApplication, ReviewCloseRule

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

logger = logging.getLogger(__name__)

_CLOSE_FIELDS = ["closed_at", "close_rule"]


class ReviewOpenFailed(RuntimeError):
    """Some app reviews could not be opened. The message gives only the
    count."""

    def __init__(self, failed: int) -> None:
        self.failed = failed
        super().__init__(f"{failed} application reviews could not be opened.")


def review_flag_count(application: PartnerApplication, *, now: datetime) -> int:
    """The signal flags that count toward an app review of ``application``.

    Flags on its direct matches created at or before ``now`` and at or
    after the latest of: ``now`` less ``ORGANIZER_REVIEW_WINDOW_DAYS``, its
    current ``direct_approved_at``, and the close of its last closed review
    (so a cleared review does not open again on the same flags), leaving
    out ``first_matches`` flags. Zero without a direct approval. Reads
    only.
    """
    # Imported here: apps.matches imports this app's models.
    from apps.matches.models import (
        SIGNAL_FLAG_REASONS,
        FlagRule,
        Match,
        MatchFlag,
        direct_match_q,
    )

    if application.direct_approved_at is None:
        return 0
    window_days: int = settings.ORGANIZER_REVIEW_WINDOW_DAYS
    bounds = [now - timedelta(days=window_days), application.direct_approved_at]
    last_closed = ApplicationReview.objects.filter(
        application_id=application.pk, closed_at__isnull=False
    ).aggregate(last=Max("closed_at"))["last"]
    if last_closed is not None:
        bounds.append(last_closed)
    return (
        MatchFlag.objects.filter(
            match__in=Match.objects.filter(
                direct_match_q(), submitted_by_application_id=application.pk
            ),
            reason__in=SIGNAL_FLAG_REASONS,
            created_at__gte=max(bounds),
            created_at__lte=now,
        )
        # A first_matches flag marks a new application's first matches,
        # which its trial already holds: a trial marker, not an unusual
        # submission.
        .exclude(rule=FlagRule.FIRST_MATCHES)
        .count()
    )


def open_flag_reviews(now: datetime | None = None) -> int:
    """Open an app review of each application with direct authority whose
    signal flags reach ``PARTNER_REVIEW_FLAG_COUNT``. Returns how many
    opened.

    Each in its own transaction, under the application's lock, checked
    again with the same ``direct_approved_at``. Safe to run twice. A
    database error on one application is logged by row id and the run goes
    on, then raises ``ReviewOpenFailed`` with how many failed.
    """
    now = now or timezone.now()
    threshold: int = settings.PARTNER_REVIEW_FLAG_COUNT
    candidates = list(
        PartnerApplication.objects.filter(
            direct_approved_at__isnull=False,
            suspended_at__isnull=True,
            revoked_at__isnull=True,
        )
        .exclude(
            pk__in=ApplicationReview.objects.filter(closed_at__isnull=True).values(
                "application_id"
            )
        )
        .order_by("pk")
    )
    opened = 0
    failed = 0
    for candidate in candidates:
        try:
            count = review_flag_count(candidate, now=now)
            if count >= threshold and _open_one(candidate, threshold, now):
                opened += 1
        except DatabaseError:
            failed += 1
            logger.error("Could not open a review of application %s.", candidate.pk)
    if failed:
        raise ReviewOpenFailed(failed)
    return opened


def _open_one(candidate: PartnerApplication, threshold: int, now: datetime) -> bool:
    # Imported here: apps.matches imports this app's models.
    from apps.matches.permissions import has_direct_authority

    with transaction.atomic():
        locked = (
            PartnerApplication.objects.select_for_update()
            .filter(pk=candidate.pk)
            .first()
        )
        if locked is None:
            # Deleted after the list was read.
            return False
        if (
            locked.direct_approved_at != candidate.direct_approved_at
            or not has_direct_authority(locked)
            or ApplicationReview.objects.filter(
                application_id=locked.pk, closed_at__isnull=True
            ).exists()
        ):
            return False
        count = review_flag_count(locked, now=now)
        if count < threshold:
            return False
        review = ApplicationReview.objects.create(application=locked, flag_count=count)
        record_event(
            action=AuditAction.APPLICATION_REVIEW_OPEN,
            target=review,
            # The client id, never the name, which may be a person's.
            after={"application": locked.client_id, "flag_count": count},
        )
    return True


def close_open_reviews(
    application: PartnerApplication,
    *,
    actor: "_User",
    reason: str,
    rule: ReviewCloseRule,
) -> int:
    """Close the open review of ``application``; return how many closed.

    For ``apps.partners.approval``: call inside the transaction that holds
    the application row's lock. One ``application_review.close`` Audit
    Event each, with ``actor``, ``reason``, and ``rule``.
    """
    open_reviews = ApplicationReview.objects.select_for_update().filter(
        application_id=application.pk, closed_at__isnull=True
    )
    count = 0
    for review in open_reviews.order_by("pk"):
        close_review(review, actor=actor, reason=reason, rule=rule)
        count += 1
    return count


def close_review(
    locked: ApplicationReview, *, actor: "_User", reason: str, rule: ReviewCloseRule
) -> None:
    """Close one open review and record it.

    For ``apps.partners.approval`` and ``close_open_reviews``: call inside
    the transaction that holds the application row's lock, then the
    review row's. It checks nothing.
    """
    before = snapshot(locked, _CLOSE_FIELDS)
    locked.closed_at = timezone.now()
    locked.close_rule = rule
    locked.save(update_fields=_CLOSE_FIELDS)
    record_event(
        action=AuditAction.APPLICATION_REVIEW_CLOSE,
        target=locked,
        actor=actor,
        before=before,
        after=snapshot(locked, _CLOSE_FIELDS),
        reason=reason,
    )
