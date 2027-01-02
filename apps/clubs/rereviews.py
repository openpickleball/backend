"""Re-reviews of verified Organizers (#394, ADR 0064 as amended).

A Re-review puts a verified Organizer, trial included, back in the
moderators' review queue. It opens in two ways, each with one
``organizer_rereview.open`` Audit Event (no actor) in the same
transaction:

- ``admin_added``: an admin member is added through self-service (an
  accepted admin invite, or a promotion from match manager to admin) on a
  verified Organizer, read under its lock. ``apps.clubs.self_service``
  calls ``open_rereview`` inside that change. A staff change in the admin
  opens none (staff are trusted; a known limit).
- ``unusual_flags``: the 15 minute check (``open_flag_rereviews``, run by
  ``apps.clubs.tasks.open_unusual_reviews``, #977) counts the
  signal flags (``SIGNAL_FLAG_REASONS``, leaving out ``first_matches``,
  a trial marker) on matches of the Organizer's
  Events since the latest of the window start
  (``ORGANIZER_REVIEW_WINDOW_DAYS``), its current ``verified_at``, and the
  close of its last re-review, and opens one at
  ``ORGANIZER_REREVIEW_FLAG_COUNT``.

At most one is open per Organizer (checked under the Organizer lock, with
a partial unique constraint behind it), and a trigger while one is open
opens no second. Flags that reach the threshold while one for an added
admin is open are stored on it once (``flag_count``), with one
``organizer_rereview.flags`` Audit Event (no actor), because whoever took
over an admin's Account can add an admin first. Any other trigger while one
is open does nothing. A moderator (``apps.clubs.reports.may_close``) clears one with a
required reason (``clear_rereview``, rule ``moderator``), and
``unverify_organizer`` closes the open one under its Organizer lock
(``close_open_rereviews``, rule ``organizer_unverified``), each with one
``organizer_rereview.close`` Audit Event. A re-review changes nothing
else: no Organizer, Match, flag, or rating field, and no authority.
Opening one sends nothing. The same check then emails the moderators who
may act on it, once, and once more when flags are found later on one for an
added admin (``apps.clubs.review_emails``, ADR 0184). The Organizer is never
told.

Lock order: ``open_rereview`` runs under the caller's Organizer lock
(``FOR UPDATE``); the flag check locks the Organizer row, then its open
re-review, as ``unverify_organizer`` does;
``clear_rereview`` locks only the re-review row, never the Organizer, as
``close_report`` does.
"""

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import DatabaseError, transaction
from django.db.models import Max, Q
from django.utils import timezone

from apps.audit.models import AuditAction
from apps.audit.services import record_event, snapshot
from apps.clubs.models import Organizer, OrganizerRereview, RereviewTrigger
from apps.clubs.reports import may_close
from apps.matches.models import SIGNAL_FLAG_REASONS, FlagRule, MatchFlag

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser, _User

logger = logging.getLogger(__name__)

RULE_MODERATOR = "moderator"
RULE_ORGANIZER_UNVERIFIED = "organizer_unverified"

# Fixed texts, never a submitted value.
_NOT_ALLOWED = "Only a moderator who is not a member of the organizer may clear it."
_REASON_REQUIRED = "Give a reason to clear the re-review."
_CLOSE_FIELDS = ["closed_at", "close_rule"]
# An open re-review that flags found later are stored on.
_TAKES_FLAGS = Q(trigger=RereviewTrigger.ADMIN_ADDED, flag_count__isnull=True)


class NotAllowedToClearRereview(PermissionError):
    """The actor may not clear this re-review."""

    def __init__(self) -> None:
        super().__init__(_NOT_ALLOWED)


class RereviewOpenFailed(RuntimeError):
    """Some re-reviews could not be opened. The message gives only the
    count."""

    def __init__(self, failed: int) -> None:
        self.failed = failed
        super().__init__(f"{failed} organizer re-reviews could not be opened.")


def open_rereview(
    organizer: Organizer, *, trigger: str, flag_count: int | None = None
) -> bool:
    """Open a re-review of ``organizer``; True when one opened.

    Call inside a transaction that holds the Organizer row ``FOR
    UPDATE``, after checking it is verified. Returns False and records
    nothing when one is already open.
    """
    trigger = RereviewTrigger(trigger)
    if OrganizerRereview.objects.filter(
        organizer_id=organizer.pk, closed_at__isnull=True
    ).exists():
        return False
    rereview = OrganizerRereview.objects.create(
        organizer=organizer, trigger=trigger, flag_count=flag_count
    )
    record_event(
        action=AuditAction.ORGANIZER_REREVIEW_OPEN,
        target=rereview,
        # The Organizer's OPEN Code, never its name (ADR 0009).
        after={
            "organizer": organizer.public_code,
            "trigger": str(trigger),
            "flag_count": flag_count,
        },
    )
    return True


def rereview_flag_count(organizer: Organizer, *, now: datetime) -> int:
    """The signal flags that count toward a re-review of ``organizer``.

    Flags on matches of its Events created at or before ``now`` and at or
    after the latest of: ``now`` less ``ORGANIZER_REVIEW_WINDOW_DAYS``,
    its current ``verified_at``, and the close of its last closed
    re-review (so a cleared re-review does not open again on the same
    flags), leaving out ``first_matches`` flags (trial markers). Zero for
    an unverified Organizer. Reads only.
    """
    if organizer.verified_at is None:
        return 0
    window_days: int = settings.ORGANIZER_REVIEW_WINDOW_DAYS
    bounds = [now - timedelta(days=window_days), organizer.verified_at]
    last_closed = OrganizerRereview.objects.filter(
        organizer_id=organizer.pk, closed_at__isnull=False
    ).aggregate(last=Max("closed_at"))["last"]
    if last_closed is not None:
        bounds.append(last_closed)
    return (
        MatchFlag.objects.filter(
            match__event__organizer_id=organizer.pk,
            reason__in=SIGNAL_FLAG_REASONS,
            created_at__gte=max(bounds),
            created_at__lte=now,
        )
        # A first_matches flag marks a new Organizer's first matches,
        # which its trial already holds (ADR 0049, ADR 0064): a trial
        # marker, not an unusual submission.
        .exclude(rule=FlagRule.FIRST_MATCHES)
        .count()
    )


def open_flag_rereviews(now: datetime | None = None) -> int:
    """Open a re-review of each verified Organizer whose signal flags reach
    ``ORGANIZER_REREVIEW_FLAG_COUNT``, or store the count on the open one
    that an added admin opened. Returns how many opened.

    Each in its own transaction, under the Organizer lock, checked again
    with the same ``verified_at``. Safe to run twice. A database error on
    one Organizer is logged by row id and the run goes on, then raises
    ``RereviewOpenFailed`` with how many failed.
    """
    now = now or timezone.now()
    threshold: int = settings.ORGANIZER_REREVIEW_FLAG_COUNT
    candidates = list(
        Organizer.objects.filter(verified_at__isnull=False)
        .exclude(
            pk__in=OrganizerRereview.objects.filter(closed_at__isnull=True)
            .exclude(_TAKES_FLAGS)
            .values("organizer_id")
        )
        .order_by("pk")
    )
    opened = 0
    failed = 0
    for candidate in candidates:
        try:
            count = rereview_flag_count(candidate, now=now)
            if count >= threshold and _open_one(candidate, threshold, now):
                opened += 1
        except DatabaseError:
            failed += 1
            logger.error("Could not open a re-review of organizer %s.", candidate.pk)
    if failed:
        raise RereviewOpenFailed(failed)
    return opened


def _open_one(candidate: Organizer, threshold: int, now: datetime) -> bool:
    with transaction.atomic():
        locked = Organizer.objects.select_for_update().filter(pk=candidate.pk).first()
        if locked is None:
            # Deleted after the list was read.
            return False
        if locked.verified_at is None or locked.verified_at != candidate.verified_at:
            return False
        rereview = (
            OrganizerRereview.objects.select_for_update()
            .filter(organizer_id=locked.pk, closed_at__isnull=True)
            .first()
        )
        # Counted after both locks: a clear that came first starts a new count.
        count = rereview_flag_count(locked, now=now)
        if count < threshold:
            return False
        if rereview is None:
            return open_rereview(
                locked, trigger=RereviewTrigger.UNUSUAL_FLAGS, flag_count=count
            )
        if (
            rereview.trigger == RereviewTrigger.ADMIN_ADDED
            and rereview.flag_count is None
        ):
            _store_flags(rereview, locked, count)
    return False


def _store_flags(rereview: OrganizerRereview, organizer: Organizer, count: int) -> None:
    rereview.flag_count = count
    rereview.save(update_fields=["flag_count"])
    record_event(
        action=AuditAction.ORGANIZER_REREVIEW_FLAGS,
        target=rereview,
        # The Organizer's OPEN Code, never its name (ADR 0009).
        after={"organizer": organizer.public_code, "flag_count": count},
    )


def clear_rereview(
    rereview: OrganizerRereview, *, actor: "_User | AnonymousUser", reason: str
) -> bool:
    """Clear ``rereview`` as a moderator, with a required ``reason``.

    Raises ``NotAllowedToClearRereview`` for an actor ``may_close``
    refuses and ``ValueError`` for a blank reason. Returns False and
    records nothing when it is already closed. Locks only the re-review
    row.
    """
    if not may_close(actor, rereview.organizer_id):
        raise NotAllowedToClearRereview
    if not reason.strip():
        raise ValueError(_REASON_REQUIRED)
    with transaction.atomic():
        locked = OrganizerRereview.objects.select_for_update().get(pk=rereview.pk)
        if locked.closed_at is not None:
            return False
        _close(locked, actor=actor, reason=reason, rule=RULE_MODERATOR)
    rereview.closed_at = locked.closed_at
    rereview.close_rule = locked.close_rule
    return True


def close_open_rereviews(organizer: Organizer, *, actor: "_User", reason: str) -> int:
    """Close the open re-review of ``organizer`` as unverified; return how
    many closed.

    For ``apps.clubs.services.unverify_organizer``: call inside the
    transaction that holds the Organizer row's lock. One
    ``organizer_rereview.close`` Audit Event each, with ``actor`` and
    ``reason``.
    """
    rereviews = OrganizerRereview.objects.select_for_update().filter(
        organizer_id=organizer.pk, closed_at__isnull=True
    )
    count = 0
    for rereview in rereviews.order_by("pk"):
        _close(rereview, actor=actor, reason=reason, rule=RULE_ORGANIZER_UNVERIFIED)
        count += 1
    return count


def _close(
    locked: OrganizerRereview,
    *,
    actor: "_User | AnonymousUser | None",
    reason: str,
    rule: str,
) -> None:
    before = snapshot(locked, _CLOSE_FIELDS)
    locked.closed_at = timezone.now()
    locked.close_rule = rule
    locked.save(update_fields=_CLOSE_FIELDS)
    record_event(
        action=AuditAction.ORGANIZER_REREVIEW_CLOSE,
        target=locked,
        actor=actor,
        before=before,
        after=snapshot(locked, _CLOSE_FIELDS),
        reason=reason,
    )
