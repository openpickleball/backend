"""Verify and unverify Organizers.

A verified Organizer's submissions count as confirmed once its trial has
ended (ADR 0064; CLAUDE.md, hard rule 8), so these are the only ways to change ``verified_at`` and
``verified_by``. Each refuses, before any write, an actor that is not an
active Account with ``clubs.verify_organizer``, or that is a member of the
Organizer. A change records one Audit Event in the same transaction. An
unverify that changes the status also closes every open Organizer Report
on it (``apps.clubs.reports``) in that transaction, with one
``organizer_report.close`` Audit Event each, and a verify that changes
the status closes the Organizer's open Verification Request
(``apps.clubs.verification_requests``) with one
``organizer_verification_request.close`` event, rule ``verified``. A
call that would change
nothing records nothing. Each call sets
``organizer.verification_changed`` to whether that call changed the
status, so a caller (the admin) reports only its own changes.

A verify needs evidence from the Organizer's open Verification Request
(#372, ADR 0064), for staff too: the moderator names the evidence level
they accept (``strong`` or ``basic``), and the request must meet it
(``apps.clubs.verification_requests.evidence_problem``). Without an open
request, or with too little evidence, the verify raises
``VerificationEvidenceRefused`` and writes nothing. An admin member can
withdraw a request and send another (#687), so the moderator may name the
request they read (``reviewed_request``): one that is not the open request
is refused, and after a withdrawal naming it is required. The accepted
level is stored on the Organizer (``evidence_level``, cleared on
unverify), in the verify Audit Event, and on the request it closes.

A verify that changes the status starts the Organizer's trial (#371,
ADR 0064): ``trial_ended_at`` is cleared and ``trial_days`` holds the
moderator's longer trial, if any, and at least the shortest trial for
the level (``minimum_trial_days``). ``apps.clubs.trials`` ends it.

``end_member_holds`` lets a moderator end an Organizer's New Member Holds
early (#232, ADR 0057), with a required reason in each event.
"""

from typing import TYPE_CHECKING

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Now
from django.utils import timezone
from oauth2_provider.models import get_application_model

from apps.audit.access import save_access_row
from apps.audit.admin_actions import REASON_MAX_LENGTH
from apps.audit.models import AuditAction
from apps.audit.services import record_event, snapshot
from apps.clubs.models import (
    CLOSED_ORGANIZER_MESSAGE,
    VERIFY_PERMISSION,
    EvidenceLevel,
    Organizer,
    OrganizerMember,
    OrganizerVerificationRequest,
)
from apps.clubs.notices import (
    ORGANIZER,
    NoticeKind,
    SecurityNotice,
    account_ids,
    schedule_notice,
)
from apps.clubs.reports import (
    RULE_ORGANIZER_UNVERIFIED,
    close_open_reports,
    may_close,
)
from apps.clubs.rereviews import close_open_rereviews
from apps.clubs.verification_requests import (
    close_open_verification_requests,
    evidence_problem,
    withdrawn_before,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser, _User

# The trial fields and the evidence level are not personal data (#371,
# #372). Every verification that changes the status clears
# ``trial_ended_at``, so it starts a new trial.
_FIELDS = [
    "verified_at",
    "verified_by",
    "trial_ended_at",
    "trial_days",
    "evidence_level",
]


# The longest trial a moderator may give, in days (the setting's range).
MAX_TRIAL_DAYS = 36500


# Fixed texts, never a submitted value.
NO_OPEN_REQUEST_MESSAGE = (
    "This organizer has no open verification request. Verify only on one."
)
REQUEST_NUMBER_NEEDED_MESSAGE = (
    "This organizer withdrew an earlier request. Read the open request and "
    "give its request number."
)
REQUEST_NUMBER_WRONG_MESSAGE = (
    "The open request is not the one with this request number. Read the open "
    "request again."
)
INVALID_LEVEL_MESSAGE = "Choose an evidence level: strong or basic."
TRIAL_DAYS_MESSAGE = (
    "A longer trial is a whole number of days, at least the shortest trial "
    "for the evidence level."
)


class NotAllowedToVerify(PermissionError):
    """The actor may not verify or unverify this Organizer."""


class VerificationEvidenceRefused(ValueError):
    """The Organizer has no open Verification Request, it is not the one
    the moderator read (#687), or it does not meet the evidence level the
    moderator named (#372), or the Organizer is closed (#889). Fixed text
    naming what is missing."""


class NotAllowedToEndHolds(PermissionError):
    """The actor may not end this Organizer's New Member Holds."""


def end_member_holds(
    organizer: Organizer, *, actor: "_User | AnonymousUser", reason: str
) -> int:
    """End every New Member Hold still in force on ``organizer`` (#232,
    ADR 0057) and return how many.

    For an actor ``apps.clubs.reports.may_close`` allows (active, with
    ``clubs.verify_organizer``, not a member of the Organizer):
    ``NotAllowedToEndHolds`` otherwise, and ``ValueError`` for a blank
    reason or one over ``REASON_MAX_LENGTH``, both before any write. Under
    the Organizer lock (``FOR UPDATE``) first, each held member's
    ``hold_ends_at`` is cleared through ``save_access_row``, which records
    one ``organizer_member.change`` event with ``reason``.
    """
    if not may_close(actor, organizer.pk):
        raise NotAllowedToEndHolds(
            "Only an active Account with permission that is not a member can "
            "end new member holds."
        )
    reason = reason.strip()
    if not reason or len(reason) > REASON_MAX_LENGTH:
        raise ValueError("Give a reason of at most 1000 characters.")
    ended = 0
    with transaction.atomic():
        locked = Organizer.objects.select_for_update().get(pk=organizer.pk)
        held = OrganizerMember.objects.filter(
            organizer_id=locked.pk, hold_ends_at__gt=Now()
        ).order_by("pk")
        for member in held:
            member.hold_ends_at = None
            save_access_row(member, actor=actor, reason=reason)
            ended += 1
    return ended


def verify_organizer(
    organizer: Organizer,
    *,
    actor: "_User",
    reason: str = "",
    evidence_level: str,
    trial_days: int | None = None,
    reviewed_request: int | None = None,
) -> Organizer:
    """Mark ``organizer`` verified by ``actor`` on ``evidence_level`` and
    return it.

    Raises ``NotAllowedToVerify`` for an actor who may not. Then, after
    every actor check and before any write: ``ValueError`` for an
    ``evidence_level`` that is not ``strong`` or ``basic``, or a
    ``trial_days`` outside its range. Does nothing and records nothing
    when the Organizer is already verified. Otherwise, under the Organizer
    lock, the open Verification Request is locked and must meet the level
    (``VerificationEvidenceRefused`` when there is none or it does not),
    for staff too (#372). A grant removed after this check is accepted.
    A closed Organizer is refused the same way (#889).

    ``reviewed_request`` is the row id of the request the moderator read,
    the "Request number" on its admin page (#687). An admin member can
    withdraw that request and send another, so a number that is not the open
    request's is refused, and so is no number once the Organizer withdrew
    an earlier request (``VerificationEvidenceRefused``).

    A verification that changes the status starts a new trial (#371, ADR
    0064). ``trial_days`` gives a longer trial than the shortest for the
    level (``minimum_trial_days``): a whole number from that to 36500.
    Basic with no ``trial_days`` stores that shortest trial. Both, and the
    level, are stored on the Organizer and in the Audit Event, and the
    level on the closed request.
    """
    return _set_verified(
        organizer,
        actor=actor,
        reason=reason,
        verified=True,
        trial_days=trial_days,
        evidence_level=evidence_level,
        reviewed_request=reviewed_request,
    )


def minimum_trial_days(evidence_level: str) -> int:
    """The shortest trial for ``evidence_level``, in days: the larger of
    ``ORGANIZER_TRIAL_DAYS_BASIC`` and ``ORGANIZER_TRIAL_DAYS`` for basic,
    ``ORGANIZER_TRIAL_DAYS`` for strong (#372)."""
    default: int = settings.ORGANIZER_TRIAL_DAYS
    if evidence_level == EvidenceLevel.BASIC:
        return max(int(settings.ORGANIZER_TRIAL_DAYS_BASIC), default)
    return default


def _check_evidence_level(evidence_level: object) -> str:
    """Refuse a level that is not one of the two, with fixed text."""
    if not isinstance(evidence_level, str) or evidence_level not in (
        EvidenceLevel.values
    ):
        raise ValueError(INVALID_LEVEL_MESSAGE)
    return evidence_level


def _check_trial_days(trial_days: int | None, evidence_level: str) -> None:
    """Refuse a longer trial outside its range, with fixed text."""
    if trial_days is not None and (
        isinstance(trial_days, bool)
        or not isinstance(trial_days, int)
        or not minimum_trial_days(evidence_level) <= trial_days <= MAX_TRIAL_DAYS
    ):
        raise ValueError(TRIAL_DAYS_MESSAGE)


def _check_evidence(
    locked: Organizer, evidence_level: str, reviewed_request: int | None
) -> None:
    """Lock the open request and refuse unless it is the one the moderator
    read (#687) and it meets the level. Under the Organizer lock, which a
    withdrawal and a new request also take, before any write."""
    request = (
        OrganizerVerificationRequest.objects.select_for_update()
        .filter(organizer_id=locked.pk, closed_at__isnull=True)
        .first()
    )
    if request is None:
        raise VerificationEvidenceRefused(NO_OPEN_REQUEST_MESSAGE)
    if reviewed_request is None:
        if withdrawn_before(request):
            raise VerificationEvidenceRefused(REQUEST_NUMBER_NEEDED_MESSAGE)
    elif reviewed_request != request.pk:
        raise VerificationEvidenceRefused(REQUEST_NUMBER_WRONG_MESSAGE)
    problem = evidence_problem(request, evidence_level)
    if problem is not None:
        raise VerificationEvidenceRefused(problem)


def unverify_organizer(
    organizer: Organizer, *, actor: "_User", reason: str = ""
) -> Organizer:
    """Remove ``organizer``'s verification and return it.

    Raises ``NotAllowedToVerify`` for an actor who may not. A change also
    closes every open Organizer Report on it and its open Re-review (#394)
    in the same transaction, one ``organizer_report.close`` or
    ``organizer_rereview.close`` Audit Event each, with ``actor`` and
    ``reason``, and turns a listed Organizer's public listing off with
    one ``organizer.change`` event (#539). Does nothing and records nothing when the Organizer is not
    verified.
    """
    return _set_verified(organizer, actor=actor, reason=reason, verified=False)


def _owns_acting_application(organizer: Organizer, account: "_User") -> bool:
    """True when ``account`` owns an application ``organizer`` owns or
    granted an Organizer Application Grant. Read from the database."""
    application_model = get_application_model()
    return bool(
        application_model._default_manager.filter(
            Q(organizer_id=organizer.pk)
            | Q(organizer_grants__organizer_id=organizer.pk),
            user_id=account.pk,
        ).exists()
    )


def _set_verified(
    organizer: Organizer,
    *,
    actor: "_User",
    reason: str,
    verified: bool,
    trial_days: int | None = None,
    evidence_level: str = "",
    reviewed_request: int | None = None,
) -> Organizer:
    organizer.verification_changed = False
    if not (
        actor.is_authenticated and actor.is_active and actor.has_perm(VERIFY_PERMISSION)
    ):
        raise NotAllowedToVerify(
            "Only an active Account with permission can verify an organizer."
        )
    with transaction.atomic():
        # The lock makes concurrent calls run in turn, so at most one of
        # them changes the row and records an event.
        locked = Organizer.objects.select_for_update().get(pk=organizer.pk)
        if OrganizerMember.objects.filter(organizer=locked, account=actor).exists():
            raise NotAllowedToVerify(
                "A member of an organizer cannot verify or unverify it."
            )
        if verified and _owns_acting_application(locked, actor):
            # The verifier never acts for the Organizer through an
            # application it owns (#231, ADR 0118). Only verify: an admin
            # grants any approved application without its owner's
            # consent, so an unverify by its owner is never refused.
            raise NotAllowedToVerify(
                "The owner of an application that acts for an organizer "
                "cannot verify it."
            )
        # After every actor check, before any write.
        if verified:
            if locked.is_closed:
                # Final (#889): nobody verifies a closed Organizer.
                raise VerificationEvidenceRefused(CLOSED_ORGANIZER_MESSAGE)
            evidence_level = _check_evidence_level(evidence_level)
            _check_trial_days(trial_days, evidence_level)
        changed = locked.is_verified != verified
        if changed and verified:
            # Evidence comes only from an open request (#372).
            _check_evidence(locked, evidence_level, reviewed_request)
        if changed:
            before = snapshot(locked, _FIELDS)
            # Each verification starts a new trial (#371); an unverify
            # leaves no trial behind.
            locked.trial_ended_at = None
            if verified:
                locked.verified_at = timezone.now()
                locked.verified_by = actor
                locked.evidence_level = evidence_level
                if trial_days is None and evidence_level == EvidenceLevel.BASIC:
                    # The longer trial for basic evidence (#372).
                    trial_days = minimum_trial_days(evidence_level)
                locked.trial_days = trial_days
            else:
                locked.verified_at = None
                locked.verified_by = None
                locked.trial_days = None
                locked.evidence_level = ""
            # An unverify takes the Organizer off the public listing (#539,
            # the owner's decision of 2026-12-10): after a new verification
            # an adult admin opts in again.
            unlisted = not verified and locked.listed
            if unlisted:
                locked.listed = False
            locked.save(update_fields=[*_FIELDS, "listed"] if unlisted else _FIELDS)
            record_event(
                action=(
                    AuditAction.ORGANIZER_VERIFY
                    if verified
                    else AuditAction.ORGANIZER_UNVERIFY
                ),
                target=locked,
                actor=actor,
                before=before,
                after=snapshot(locked, _FIELDS),
                reason=reason,
            )
            if unlisted:
                record_event(
                    action=AuditAction.ORGANIZER_CHANGE,
                    target=locked,
                    actor=actor,
                    before={"listed": True},
                    after={"listed": False},
                )
            # The admins hear of it once the change commits (#232).
            schedule_notice(
                SecurityNotice(
                    kind=(
                        NoticeKind.ORGANIZER_VERIFIED
                        if verified
                        else NoticeKind.ORGANIZER_UNVERIFIED
                    ),
                    scope=ORGANIZER,
                    scope_id=locked.pk,
                    code=locked.public_code,
                    exclude=account_ids(actor),
                )
            )
            if verified:
                # Under the Organizer lock, so a request made meanwhile
                # waits and then sees the Organizer verified (409).
                close_open_verification_requests(
                    locked,
                    actor=actor,
                    reason=reason,
                    evidence_level=evidence_level,
                )
            else:
                # In the same transaction, under the Organizer lock, so a
                # report filed meanwhile waits and then sees it unverified.
                close_open_reports(
                    locked,
                    actor=actor,
                    reason=reason,
                    rule=RULE_ORGANIZER_UNVERIFIED,
                )
                # And its open re-review (#394), under the same lock.
                close_open_rereviews(locked, actor=actor, reason=reason)
    organizer.verified_at = locked.verified_at
    organizer.verification_changed = changed
    organizer.verified_by_id = locked.verified_by_id
    organizer.trial_ended_at = locked.trial_ended_at
    organizer.trial_days = locked.trial_days
    organizer.evidence_level = locked.evidence_level
    return organizer
