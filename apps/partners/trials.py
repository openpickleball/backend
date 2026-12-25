"""The trial of a Partner Application newly approved for direct submission
(#557, ADR 0128).

An application is in its trial while it is approved for direct submission
and its ``direct_trial_ended_at`` is empty
(``PartnerApplication.in_direct_trial``). Whatever clears the approval
clears the trial's end too (``apps.partners.approval``), so a new
approval starts a new trial. A suspension keeps both, and the days go on
passing meanwhile.

While it is in its trial, a direct match it records is a trial match
(``Match.application_trial``): created pending, it counts once a player
on each team confirms it or a moderator releases it
(``apps.matches.workflow``), and the application corrects and voids none
of its direct matches (#558). The Organizer trial (``apps.clubs.trials``,
#371) is the pattern, with its own settings.

The daily task ``end_direct_trials`` ends a trial only when all of these
hold, checked again under the application's row lock:

1. the application has direct authority
   (``apps.matches.permissions.has_direct_authority``);
2. at least ``PARTNER_TRIAL_MATCHES`` of its trial matches, recorded at
   or after its current ``direct_approved_at``, are confirmed;
3. at least ``PARTNER_TRIAL_DAYS`` days have passed since that approval;
4. none of its direct matches is disputed;
5. no open ``possible_duplicate`` flag (unresolved, neither side voided)
   has a side that is one of its direct matches.

The end sets ``direct_trial_ended_at`` with one
``oauth_app.direct_trial_end`` Audit Event and no actor. It locks only
the application row (``FOR UPDATE``), never a Match or a Player, so it
adds no lock cycle with ``apps.matches.services.hold_direct_authority``,
which takes that row last. A dispute or flag that commits between the
recheck and the end is not seen (accepted, as for an Organizer: either
one leaves its match out of the count until settled).
"""

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import DatabaseError, transaction
from django.utils import timezone

from apps.audit.models import AuditAction
from apps.audit.services import record_event, snapshot
from apps.clubs.trials import TrialProgress, unsettled
from apps.partners.models import PartnerApplication

if TYPE_CHECKING:
    from django.db.models import QuerySet

    from apps.matches.models import Match

logger = logging.getLogger(__name__)

_END_FIELDS = ["direct_trial_ended_at"]


class TrialEndFailed(RuntimeError):
    """Some trials could not be ended. The message gives only the count."""

    def __init__(self, failed: int) -> None:
        self.failed = failed
        super().__init__(f"{failed} application trials could not be ended.")


def trial_matches(application: PartnerApplication) -> "QuerySet[Match]":
    """The trial matches of the application's current trial. Read only.

    Its matches with ``application_trial`` set, recorded at or after its
    current ``direct_approved_at``. Empty without a direct approval.
    """
    # Imported here: apps.matches imports this app's models.
    from apps.matches.models import Match

    if application.direct_approved_at is None:
        return Match.objects.none()
    return Match.objects.filter(
        submitted_by_application_id=application.pk,
        application_trial=True,
        created_at__gte=application.direct_approved_at,
    )


def _confirmed_count(application: PartnerApplication) -> int:
    from apps.matches.models import MatchStatus

    return trial_matches(application).filter(status=MatchStatus.CONFIRMED).count()


def trial_progress(application: PartnerApplication) -> TrialProgress:
    """The trial's progress, from the values on ``application``."""
    required: int = settings.PARTNER_TRIAL_MATCHES
    if not application.in_direct_trial:
        return TrialProgress(
            in_trial=False,
            confirmed_matches=0,
            matches_required=required,
            earliest_end=None,
        )
    assert application.direct_approved_at is not None  # noqa: S101 - for mypy: in_direct_trial requires it
    return TrialProgress(
        in_trial=True,
        confirmed_matches=_confirmed_count(application),
        matches_required=required,
        earliest_end=application.direct_approved_at
        + timedelta(days=settings.PARTNER_TRIAL_DAYS),
    )


def trial_complete(
    application: PartnerApplication, *, now: datetime | None = None
) -> bool:
    """True when every condition to end the trial holds (module docstring).

    Reads the trial from ``application`` and the rest from the database.
    False for an application that is not in its trial.
    """
    from apps.matches.models import Match, direct_match_q
    from apps.matches.permissions import has_direct_authority

    if not application.in_direct_trial:
        return False
    assert application.direct_approved_at is not None  # noqa: S101 - for mypy: in_direct_trial requires it
    now = now or timezone.now()
    days = timedelta(days=settings.PARTNER_TRIAL_DAYS)
    if now < application.direct_approved_at + days:
        return False
    if not has_direct_authority(application):
        return False
    if _confirmed_count(application) < settings.PARTNER_TRIAL_MATCHES:
        return False
    return not unsettled(
        Match.objects.filter(
            direct_match_q(), submitted_by_application_id=application.pk
        )
    )


def end_direct_trials(now: datetime | None = None) -> int:
    """End every trial whose conditions all hold. Returns how many ended.

    Each application ends in its own transaction: under its row lock the
    conditions are checked again, and the direct approval it was judged
    on must be the stored one. One ``oauth_app.direct_trial_end`` Audit
    Event with no actor records each end. Safe to run twice. A database
    error on one application is logged by row id and the run goes on,
    then raises ``TrialEndFailed`` with how many failed.
    """
    now = now or timezone.now()
    candidates = list(
        PartnerApplication.objects.filter(
            direct_approved_at__isnull=False,
            direct_trial_ended_at__isnull=True,
            suspended_at__isnull=True,
            revoked_at__isnull=True,
        ).order_by("pk")
    )
    ended = 0
    failed = 0
    for candidate in candidates:
        try:
            if trial_complete(candidate, now=now) and _end_one(candidate, now):
                ended += 1
        except DatabaseError:
            failed += 1
            logger.error("Could not end the trial of application %s.", candidate.pk)
    if failed:
        raise TrialEndFailed(failed)
    return ended


def _end_one(candidate: PartnerApplication, now: datetime) -> bool:
    with transaction.atomic():
        locked = PartnerApplication.objects.select_for_update().get(pk=candidate.pk)
        if (
            locked.direct_approved_at != candidate.direct_approved_at
            or not trial_complete(locked, now=now)
        ):
            return False
        before = snapshot(locked, _END_FIELDS)
        locked.direct_trial_ended_at = now
        locked.save(update_fields=_END_FIELDS)
        after = snapshot(locked, _END_FIELDS)
        after["confirmed_matches"] = _confirmed_count(locked)
        after["trial_days"] = settings.PARTNER_TRIAL_DAYS
        record_event(
            action=AuditAction.OAUTH_APP_DIRECT_TRIAL_END,
            target=locked,
            before=before,
            after=after,
        )
    return True
