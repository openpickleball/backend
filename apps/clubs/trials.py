"""The trial of a newly verified Organizer (#371, ADR 0064).

An Organizer is in its trial while it is verified and its
``trial_ended_at`` is empty. Every verification that changes the status
starts a new trial (``apps.clubs.services.verify_organizer`` clears
``trial_ended_at``), so unverifying and verifying again starts over.

While an Organizer is in its trial, a match recorded for one of its
Events is a trial match (``Match.organizer_trial``): created pending, it
counts once a player on each team confirms it or a moderator releases it
(``apps.matches.workflow``). The Organizer and its applications never
confirm a trial match alone (``apps.matches.permissions``).

The daily task ``end_organizer_trials`` ends a trial only when all of
these hold, checked again under the Organizer lock:

1. at least ``ORGANIZER_TRIAL_MATCHES`` trial matches on its Events,
   recorded at or after its current ``verified_at``, are confirmed;
2. at least the trial's days (the larger of ``ORGANIZER_TRIAL_DAYS`` and
   ``Organizer.trial_days``: the level's shortest trial, which a basic
   verification always stores, or a moderator's longer one, #372) have
   passed since its current ``verified_at``;
3. no Match on any of its Events is disputed;
4. no open ``possible_duplicate`` flag (unresolved, neither side voided)
   has a side that is a Match on one of its Events.

The end sets ``trial_ended_at`` with one ``organizer.trial_end`` Audit
Event and no actor. It locks only the Organizer row (``FOR UPDATE``),
never an Event, Player, or Match, so it adds no lock cycle with
``record_match`` and ``edit_match``, which take the Organizer ``FOR KEY
SHARE`` after the Event, their advisory locks, and the Players' share
locks. Account deletion takes the Player and then the Organizer ``FOR
UPDATE``, which is why those paths lock the Organizer after the
Players. A dispute
or flag that commits between the recheck and the end is not seen
(accepted: the conditions are read once more under the lock, and both
leave the match out of the count until settled).
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import DatabaseError, transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from apps.audit.models import AuditAction
from apps.audit.services import record_event, snapshot
from apps.clubs.models import Organizer

if TYPE_CHECKING:
    from apps.matches.models import Match

logger = logging.getLogger(__name__)

_END_FIELDS = ["trial_ended_at"]


class TrialEndFailed(RuntimeError):
    """Some trials could not be ended. The message gives only the count."""

    def __init__(self, failed: int) -> None:
        self.failed = failed
        super().__init__(f"{failed} organizer trials could not be ended.")


def trial_length_days(organizer: Organizer) -> int:
    """The trial's days: the larger of the setting and the moderator's
    longer trial, so a setting raised later is never shortened."""
    days: int = settings.ORGANIZER_TRIAL_DAYS
    return max(days, organizer.trial_days or 0)


def trial_matches(organizer: Organizer) -> "QuerySet[Match]":
    """The trial matches of the Organizer's current trial. Read only.

    Matches on its Events with ``organizer_trial`` set, recorded at or
    after its current ``verified_at``. Empty for an unverified Organizer.
    """
    # Imported here: apps.matches imports this app's models.
    from apps.matches.models import Match

    if organizer.verified_at is None:
        return Match.objects.none()
    return Match.objects.filter(
        event__organizer_id=organizer.pk,
        organizer_trial=True,
        created_at__gte=organizer.verified_at,
    )


@dataclass(frozen=True)
class TrialProgress:
    """Where a trial stands, for an Organizer's members and for moderators
    (an application's too, ``apps.partners.trials``, #557).

    ``earliest_end`` is the soonest time the trial can end on its days
    alone, None when the Organizer or application is not in its trial.
    """

    in_trial: bool
    confirmed_matches: int
    matches_required: int
    earliest_end: datetime | None


def _confirmed_count(organizer: Organizer) -> int:
    from apps.matches.models import MatchStatus

    return trial_matches(organizer).filter(status=MatchStatus.CONFIRMED).count()


def trial_progress(organizer: Organizer) -> TrialProgress:
    """The trial's progress, from the values on ``organizer``."""
    required: int = settings.ORGANIZER_TRIAL_MATCHES
    if not organizer.in_trial:
        return TrialProgress(
            in_trial=False,
            confirmed_matches=0,
            matches_required=required,
            earliest_end=None,
        )
    assert organizer.verified_at is not None  # noqa: S101 - for mypy: in_trial requires it
    return TrialProgress(
        in_trial=True,
        confirmed_matches=_confirmed_count(organizer),
        matches_required=required,
        earliest_end=organizer.verified_at
        + timedelta(days=trial_length_days(organizer)),
    )


def unsettled(matches: "QuerySet[Match]") -> bool:
    """True when one of ``matches`` is disputed, or is a side of an open
    ``possible_duplicate`` flag (unresolved, neither side voided). Either
    one keeps a trial going: an Organizer's (#371) or a Partner
    Application's (``apps.partners.trials``, #557)."""
    from apps.matches.models import FlagReason, MatchFlag, MatchStatus

    if matches.filter(status=MatchStatus.DISPUTED).exists():
        return True
    ids = matches.order_by().values("pk")
    return (
        MatchFlag.objects.filter(
            reason=FlagReason.POSSIBLE_DUPLICATE, resolved_at__isnull=True
        )
        .exclude(match__status=MatchStatus.VOIDED)
        .exclude(duplicate_of__status=MatchStatus.VOIDED)
        .filter(Q(match__in=ids) | Q(duplicate_of__in=ids))
        .exists()
    )


def trial_complete(organizer: Organizer, *, now: datetime | None = None) -> bool:
    """True when every condition to end the trial holds (module docstring).

    Reads the values on ``organizer`` and the stored matches and flags.
    False for an Organizer that is not in its trial.
    """
    from apps.matches.models import Match

    if not organizer.in_trial:
        return False
    assert organizer.verified_at is not None  # noqa: S101 - for mypy: in_trial requires it
    now = now or timezone.now()
    if now < organizer.verified_at + timedelta(days=trial_length_days(organizer)):
        return False
    if _confirmed_count(organizer) < settings.ORGANIZER_TRIAL_MATCHES:
        return False
    return not unsettled(Match.objects.filter(event__organizer_id=organizer.pk))


def end_organizer_trials(now: datetime | None = None) -> int:
    """End every trial whose conditions all hold. Returns how many ended.

    Each Organizer ends in its own transaction: under its row lock the
    conditions are checked again, and the verification it was judged on
    must be the stored one. One ``organizer.trial_end`` Audit Event with
    no actor records each end. Safe to run twice. A database error on one
    Organizer is logged by id and the run goes on, then raises
    ``TrialEndFailed`` with how many failed.
    """
    now = now or timezone.now()
    candidates = list(
        Organizer.objects.filter(
            verified_at__isnull=False, trial_ended_at__isnull=True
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
            logger.error("Could not end the trial of organizer %s.", candidate.pk)
    if failed:
        raise TrialEndFailed(failed)
    return ended


def _end_one(candidate: Organizer, now: datetime) -> bool:
    with transaction.atomic():
        locked = Organizer.objects.select_for_update().get(pk=candidate.pk)
        if locked.verified_at != candidate.verified_at or not trial_complete(
            locked, now=now
        ):
            return False
        before = snapshot(locked, _END_FIELDS)
        locked.trial_ended_at = now
        locked.save(update_fields=_END_FIELDS)
        after = snapshot(locked, _END_FIELDS)
        after["confirmed_matches"] = _confirmed_count(locked)
        after["trial_days"] = trial_length_days(locked)
        record_event(
            action=AuditAction.ORGANIZER_TRIAL_END,
            target=locked,
            before=before,
            after=after,
        )
    return True
