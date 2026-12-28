"""Reports of a Club's picture to OPEN Moderators (#885, ADR 0172), on the
model of ``apps.clubs.club_reports``.

Any active Account with a Player may report a picture it can see now with
one of the fixed reasons (``ClubPictureReportReason``), once while that
report is open. A moderator (``may_moderate_club``) removes the picture
through a report (``apps.clubs.club_pictures.moderator_remove_club_picture``)
or closes the report with a reason. A replace, an admin's own removal, and a
take down leave reports open. Each create and close records one Audit Event
in the same transaction.

The reporter is stored on the report row and as the create event's actor,
and nowhere else. Nothing tells an admin of the Club that a report exists.

Lock order: ``report_club_picture`` holds the reporter's Account (``FOR KEY
SHARE``), then the Club (``FOR NO KEY UPDATE``), then writes the report.
``close_club_picture_report`` locks only the report row. Account deletion
locks the Account, then the report rows, and never a Club.
"""

from typing import TYPE_CHECKING

from django.db import IntegrityError, transaction

from apps.accounts.locks import hold_active_account
from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.clubs.club_pictures import (
    ClubPicturesDisabled,
    close_locked_report,
    club_pictures_enabled,
    picture_shown,
)
from apps.clubs.club_reports import NotAllowedToModerate, may_moderate_club
from apps.clubs.models import Club, ClubPictureReport, ClubPictureReportReason
from apps.clubs.reports import (
    RULE_MODERATOR,
    RULE_REPORTER_DELETED,
    _constraint_name,
)
from apps.clubs.visibility import clubs_readable_by
from apps.players.models import Player

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser, _User

OPEN_REPORT_CONSTRAINT = "clubs_one_open_picture_report_per_account"

# Fixed texts, never a submitted value.
_REFUSED = "This picture cannot be reported."
_EXISTS = "You already have an open report on this picture."
_UNKNOWN_REASON = "Choose one of the listed reasons."
_REASON_REQUIRED = "Give a reason to close the report."


class ClubPictureReportRefused(PermissionError):
    """The actor may not report this picture, or there is none to see. One
    fixed message for every cause."""

    def __init__(self) -> None:
        super().__init__(_REFUSED)


class ClubPictureReportExists(ValueError):
    """The actor already has an open report on this Club's picture."""

    def __init__(self) -> None:
        super().__init__(_EXISTS)


def report_club_picture(
    club_id: int, *, actor: "_User", reason: str
) -> ClubPictureReport:
    """Store ``actor``'s report of the picture of the Club with this row id.

    Raises ``ValueError`` for a reason that is not a
    ``ClubPictureReportReason``, ``ClubPicturesDisabled`` while the switch is
    off, ``ClubPictureReportRefused`` when the actor is not an active Account
    with a Player or cannot see a picture of the Club now, and
    ``ClubPictureReportExists`` when it already has an open report on it.
    Records one ``club_picture_report.create`` Audit Event.
    """
    if not isinstance(reason, str) or reason not in ClubPictureReportReason.values:
        raise ValueError(_UNKNOWN_REASON)
    if not club_pictures_enabled():
        raise ClubPicturesDisabled
    if actor.pk is None or not (
        Player.objects.filter(account_id=actor.pk, account__is_active=True).exists()
    ):
        raise ClubPictureReportRefused
    try:
        with transaction.atomic():
            # Checked again: an Account deletion that this call waited on
            # leaves no report behind (ADR 0048).
            if not hold_active_account(actor.pk):
                raise ClubPictureReportRefused
            club = (
                Club.objects.select_for_update(no_key=True).filter(pk=club_id).first()
            )
            # Read after the wait for a take down or a removal.
            if (
                club is None
                or not picture_shown(club)
                or not clubs_readable_by(actor).filter(pk=club.pk).exists()
            ):
                raise ClubPictureReportRefused
            # A concurrent duplicate from the same Account waits on the Club
            # lock, then fails the partial unique constraint.
            with transaction.atomic():
                report = ClubPictureReport.objects.create(
                    club=club,
                    reporter_id=actor.pk,
                    reason=reason,
                    picture_version=club.picture_version,
                )
            record_event(
                action=AuditAction.CLUB_PICTURE_REPORT_CREATE,
                target=report,
                actor=actor,
                # The Club's OPEN Code, never its name, a key, or a version.
                after={"reason": reason, "club": club.public_code},
            )
    except IntegrityError as error:
        if _constraint_name(error) == OPEN_REPORT_CONSTRAINT:
            raise ClubPictureReportExists from None
        raise
    return report


def close_club_picture_report(
    report: ClubPictureReport, *, actor: "_User | AnonymousUser", reason: str
) -> bool:
    """Close ``report`` without a removal, as a moderator, with a required
    ``reason``.

    Raises ``NotAllowedToModerate`` for an actor ``may_moderate_club``
    refuses, and ``ValueError`` for a blank reason. Returns False and
    records nothing when the report is already closed. Otherwise records one
    ``club_picture_report.close`` Audit Event with rule ``moderator``.
    """
    if not may_moderate_club(actor, report.club_id):
        raise NotAllowedToModerate
    if not reason.strip():
        raise ValueError(_REASON_REQUIRED)
    with transaction.atomic():
        locked = ClubPictureReport.objects.select_for_update().get(pk=report.pk)
        if locked.closed_at is not None:
            return False
        close_locked_report(locked, actor=actor, rule=RULE_MODERATOR, reason=reason)
    report.closed_at = locked.closed_at
    return True


def delete_reporter_club_picture_reports(
    reporter: "_User", *, actor: "_User | AnonymousUser | None"
) -> int:
    """Delete every Club Picture Report ``reporter`` filed, for Account
    deletion.

    As ``apps.clubs.club_reports.delete_reporter_club_reports``: call inside
    the deletion's transaction; each open report is closed first, with one
    ``club_picture_report.close`` Audit Event naming rule
    ``reporter_deleted``, and the events stay. Locks the report rows only,
    never a Club. Returns how many rows it deleted.
    """
    reports = list(
        ClubPictureReport.objects.select_for_update()
        .filter(reporter_id=reporter.pk)
        .order_by("pk")
    )
    for report in reports:
        if report.closed_at is None:
            close_locked_report(report, actor=actor, rule=RULE_REPORTER_DELETED)
    deleted, _ = ClubPictureReport.objects.filter(
        pk__in=[report.pk for report in reports]
    ).delete()
    return int(deleted)
