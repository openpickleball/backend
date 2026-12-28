"""Reports of Clubs to OPEN Moderators (#888, ADR 0171), on the model of
``apps.clubs.reports`` for Organizers.

Any active Account with a Player may report a Club that is shown with one
of the fixed reasons (``ClubReportReason``), once while that report is open.
A moderator (``may_moderate_club``) closes a report with a reason, and a
take down closes every open report on the Club. Each create and close
records one Audit Event in the same transaction. A report changes nothing
else.

The reporter is stored on the report row and as the create event's actor,
and nowhere else. No API response or email tells anyone but the reporter
that a report exists, and a moderator who is an admin of the Club never
sees one.

Lock order: ``report_club`` holds the reporter's Account (``FOR KEY
SHARE``), then the Club (``FOR NO KEY UPDATE``), then writes the report. A
take down locks the Club (``FOR UPDATE``), then the report rows by id, so no
report lands open after it. ``close_club_report`` locks only the report row.
Account deletion locks the Account, then the report rows, and never a Club.
"""

from typing import TYPE_CHECKING

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.locks import hold_active_account
from apps.audit.models import AuditAction
from apps.audit.services import record_event, snapshot
from apps.clubs.models import (
    MODERATE_CLUB_PERMISSION,
    Club,
    ClubReport,
    ClubReportReason,
    ClubRole,
)
from apps.clubs.reports import (
    RULE_MODERATOR,
    RULE_REPORTER_DELETED,
    _constraint_name,
)
from apps.players.models import Player

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser, _User

OPEN_CLUB_REPORT_CONSTRAINT = "clubs_one_open_club_report_per_account"
RULE_CLUB_TAKEN_DOWN = "club_taken_down"

# Fixed texts, never a submitted value.
_REFUSED = "This club cannot be reported."
_EXISTS = "You already have an open report on this club."
_UNKNOWN_REASON = "Choose one of the listed reasons."
_NOT_ALLOWED = "Only a moderator who is not an admin of the club may do this."
_REASON_REQUIRED = "Give a reason to close the report."
_CLOSED_FIELDS = ["closed_at"]


class ClubReportRefused(PermissionError):
    """The actor may not report this Club, or it is not shown. One fixed
    message for every cause."""

    def __init__(self) -> None:
        super().__init__(_REFUSED)


class ClubReportExists(ValueError):
    """The actor already has an open report on this Club."""

    def __init__(self) -> None:
        super().__init__(_EXISTS)


class NotAllowedToModerate(PermissionError):
    """The actor may not act on this Club or its reports."""

    def __init__(self) -> None:
        super().__init__(_NOT_ALLOWED)


def may_moderate_club(actor: "_User | AnonymousUser", club_id: int) -> bool:
    """True when ``actor`` may see and close reports on this Club and on its
    picture, rename it, take it down, and put it back, and remove its
    picture and block further uploads: an active Account with
    ``clubs.moderate_club`` and no Club Role there."""
    return bool(
        actor.is_authenticated
        and actor.is_active
        and actor.has_perm(MODERATE_CLUB_PERMISSION)
        and not ClubRole.objects.filter(club_id=club_id, account_id=actor.pk).exists()
    )


def report_club(club_id: int, *, actor: "_User", reason: str) -> ClubReport:
    """Store ``actor``'s report of the Club with this row id.

    Raises ``ValueError`` for a reason that is not a ``ClubReportReason``,
    ``ClubReportRefused`` when the actor is not an active Account with a
    Player (read from the database) or the Club is missing or taken down,
    and ``ClubReportExists`` when the actor already has an open report on
    it. Records one ``club_report.create`` Audit Event.
    """
    if not isinstance(reason, str) or reason not in ClubReportReason.values:
        raise ValueError(_UNKNOWN_REASON)
    if actor.pk is None or not (
        Player.objects.filter(account_id=actor.pk, account__is_active=True).exists()
    ):
        raise ClubReportRefused
    try:
        with transaction.atomic():
            # Checked again: an Account deletion that this call waited on
            # leaves no report behind (ADR 0048).
            if not hold_active_account(actor.pk):
                raise ClubReportRefused
            # Not a filter on taken_down_at: read after the wait for a take
            # down (FOR UPDATE).
            club = (
                Club.objects.select_for_update(no_key=True).filter(pk=club_id).first()
            )
            if club is None or club.taken_down_at is not None:
                raise ClubReportRefused
            # A concurrent duplicate from the same Account waits on the Club
            # lock, then fails the partial unique constraint.
            with transaction.atomic():
                report = ClubReport.objects.create(
                    club=club, reporter_id=actor.pk, reason=reason
                )
            record_event(
                action=AuditAction.CLUB_REPORT_CREATE,
                target=report,
                actor=actor,
                # The Club's OPEN Code, never its name.
                after={"reason": reason, "club": club.public_code},
            )
    except IntegrityError as error:
        if _constraint_name(error) == OPEN_CLUB_REPORT_CONSTRAINT:
            raise ClubReportExists from None
        raise
    return report


def close_club_report(
    report: ClubReport, *, actor: "_User | AnonymousUser", reason: str
) -> bool:
    """Close ``report`` as a moderator, with a required ``reason``.

    Raises ``NotAllowedToModerate`` for an actor ``may_moderate_club``
    refuses, and ``ValueError`` for a blank reason. Returns False and
    records nothing when the report is already closed. Otherwise records one
    ``club_report.close`` Audit Event with rule ``moderator``.
    """
    if not may_moderate_club(actor, report.club_id):
        raise NotAllowedToModerate
    if not reason.strip():
        raise ValueError(_REASON_REQUIRED)
    with transaction.atomic():
        locked = ClubReport.objects.select_for_update().get(pk=report.pk)
        if locked.closed_at is not None:
            return False
        _close(locked, actor=actor, reason=reason, rule=RULE_MODERATOR)
    report.closed_at = locked.closed_at
    return True


def close_open_club_reports(club: Club, *, actor: "_User", reason: str) -> int:
    """Close every open report on ``club`` and return how many.

    For ``apps.clubs.club_moderation.take_down_club``: call inside the
    transaction that holds the Club row's lock. One ``club_report.close``
    Audit Event each, with rule ``club_taken_down``.
    """
    reports = ClubReport.objects.select_for_update().filter(
        club_id=club.pk, closed_at__isnull=True
    )
    count = 0
    for report in reports.order_by("pk"):
        _close(report, actor=actor, reason=reason, rule=RULE_CLUB_TAKEN_DOWN)
        count += 1
    return count


def delete_reporter_club_reports(
    reporter: "_User", *, actor: "_User | AnonymousUser | None"
) -> int:
    """Delete every Club Report ``reporter`` filed, for Account deletion.

    As ``apps.clubs.reports.delete_reporter_reports``: call inside the
    deletion's transaction; each open report is closed first, with one
    ``club_report.close`` Audit Event naming rule ``reporter_deleted``, and
    the events stay. Locks the report rows only, never a Club. Returns how
    many rows it deleted.
    """
    reports = list(
        ClubReport.objects.select_for_update()
        .filter(reporter_id=reporter.pk)
        .order_by("pk")
    )
    for report in reports:
        if report.closed_at is None:
            _close(report, actor=actor, reason="", rule=RULE_REPORTER_DELETED)
    deleted, _ = ClubReport.objects.filter(
        pk__in=[report.pk for report in reports]
    ).delete()
    return int(deleted)


def _close(
    locked: ClubReport,
    *,
    actor: "_User | AnonymousUser | None",
    reason: str,
    rule: str,
) -> None:
    before = snapshot(locked, _CLOSED_FIELDS)
    locked.closed_at = timezone.now()
    locked.save(update_fields=_CLOSED_FIELDS)
    record_event(
        action=AuditAction.CLUB_REPORT_CLOSE,
        target=locked,
        actor=actor,
        before=before,
        after={**snapshot(locked, _CLOSED_FIELDS), "rule": rule},
        reason=reason,
    )
