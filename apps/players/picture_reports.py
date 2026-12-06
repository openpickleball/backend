"""Picture Reports: reports of a player's profile picture to OPEN
Moderators (#169, ADR 0107), modeled on Organizer Reports (ADR 0037).

Any active Account with a Player may report another player's picture that
it can see now, with one fixed reason (``PictureReportReason``), once
while that report is open. A moderator (an active Account with
``players.remove_picture``) removes the picture from a report
(``apps.players.pictures.moderator_remove_picture``) or closes the report
with a reason. A replace and the player's own removal leave open
reports open, and a moderator's removal through any of them takes the
current picture, or, when there is none now, may still block uploads. Each create and close records one Audit Event in
the same transaction. A report changes nothing else.

The reporter is stored on the report row and as the create event's actor,
and nowhere else: never in an API response or an email.

Lock order: ``report_picture`` holds the reporter's Account (``FOR KEY
SHARE``), then the reported Player (``FOR NO KEY UPDATE``), so it waits
for, and is waited on by, a picture change on that Player (``FOR
UPDATE``). ``close_report`` locks only the report row. Account deletion
takes the Account, the Player, then every report row it touches (the
ones it filed and the ones on its Player) in one query ordered by row id
(``lock_for_deletion``, ADR 0048).
"""

from typing import TYPE_CHECKING, Final

from django.contrib.auth.models import AnonymousUser
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.locks import hold_active_account
from apps.audit.models import AuditAction
from apps.audit.services import record_event, snapshot
from apps.players.models import PictureReport, PictureReportReason, Player
from apps.players.pictures import (
    NotAllowedToRemove,
    PicturesDisabled,
    may_moderate,
    picture_shown_to,
    pictures_enabled,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

OPEN_REPORT_CONSTRAINT: Final = "players_one_open_picture_report_per_account"
RULE_MODERATOR: Final = "moderator"
RULE_REPORTER_DELETED: Final = "reporter_deleted"
RULE_PLAYER_DELETED: Final = "player_deleted"

# Fixed texts, never a submitted value.
_REFUSED: Final = "This picture cannot be reported."
_EXISTS: Final = "You already have an open report on this picture."
_UNKNOWN_REASON: Final = "Choose one of the listed reasons."
_REASON_REQUIRED: Final = "Give a reason to close the report."
_CLOSED_FIELDS: Final = ["closed_at"]


class ReportRefused(PermissionError):
    """The actor may not report this picture, or there is none to see.

    One fixed message for every cause, so a caller cannot tell a hidden
    picture from none, an unknown player, or a refused actor.
    """

    def __init__(self) -> None:
        super().__init__(_REFUSED)


class ReportExists(ValueError):
    """The actor already has an open report on this player's picture."""

    def __init__(self) -> None:
        super().__init__(_EXISTS)


def report_picture(player_id: int, *, actor: "_User", reason: str) -> PictureReport:
    """Store ``actor``'s report of the picture of the Player with this row id.

    Raises ``ValueError`` for a reason that is not a
    ``PictureReportReason``, ``PicturesDisabled`` while the setting is
    off, ``ReportRefused`` when the actor is not an active Account with a
    Player, the Player is the actor's own, or the actor cannot see a
    picture of it now, and ``ReportExists`` when the actor already has an
    open report on it. Records one ``picture_report.create`` event.
    """
    if not isinstance(reason, str) or reason not in PictureReportReason.values:
        raise ValueError(_UNKNOWN_REASON)
    if not pictures_enabled():
        raise PicturesDisabled
    if actor.pk is None or not (
        Player.objects.filter(account_id=actor.pk, account__is_active=True).exists()
    ):
        raise ReportRefused
    try:
        with transaction.atomic():
            if not hold_active_account(actor.pk):
                raise ReportRefused
            player = (
                Player.objects.select_for_update(no_key=True, of=("self",))
                .select_related("privacy", "account")
                .filter(pk=player_id)
                .first()
            )
            if (
                player is None
                or player.account_id == actor.pk
                or not picture_shown_to(player, actor)
            ):
                raise ReportRefused
            # A concurrent duplicate from the same Account waits on the
            # Player lock, then fails the partial unique constraint.
            with transaction.atomic():
                report = PictureReport.objects.create(
                    player=player,
                    reporter_id=actor.pk,
                    reason=reason,
                    picture_version=player.picture_version,
                )
            record_event(
                action=AuditAction.PICTURE_REPORT_CREATE,
                target=report,
                actor=actor,
                # The Player's OPEN Code, never a name, key, or version.
                after={"reason": reason, "player": player.public_code},
            )
    except IntegrityError as error:
        if _constraint_name(error) == OPEN_REPORT_CONSTRAINT:
            raise ReportExists from None
        raise
    return report


def _constraint_name(error: IntegrityError) -> str | None:
    diag = getattr(error.__cause__, "diag", None)
    name = getattr(diag, "constraint_name", None)
    return name if isinstance(name, str) else None


def close_report(
    report: PictureReport, *, actor: "_User | AnonymousUser", reason: str
) -> bool:
    """Close ``report`` without a removal, as a moderator, with a reason.

    Raises ``NotAllowedToRemove`` for an actor who is not an active
    Account with ``players.remove_picture``, and ``ValueError`` for a
    blank reason. Returns False and records nothing when it is already
    closed. Otherwise records one ``picture_report.close`` event with
    rule ``moderator``.
    """
    if not may_moderate(actor):
        raise NotAllowedToRemove
    if not reason.strip():
        raise ValueError(_REASON_REQUIRED)
    with transaction.atomic():
        locked = PictureReport.objects.select_for_update().get(pk=report.pk)
        if locked.closed_at is not None:
            return False
        close_locked(locked, actor=actor, rule=RULE_MODERATOR, reason=reason)
    report.closed_at = locked.closed_at
    return True


def lock_for_deletion(reporter: "_User", player: Player | None) -> None:
    """Lock every report ``reporter`` filed and every report on ``player``
    in one query ordered by row id, for Account deletion (#116).

    Call inside the deletion's transaction, after the Account and Player
    locks and before any other report lock. Two Accounts that reported
    each other's pictures, deleted at once, then take the rows in the
    same order, so neither holds a row the other waits for.
    """
    touched = Q(reporter_id=reporter.pk)
    if player is not None:
        touched |= Q(player_id=player.pk)
    list(PictureReport.objects.select_for_update().filter(touched).order_by("pk"))


def delete_reporter_reports(
    reporter: "_User", *, actor: "_User | AnonymousUser | None"
) -> int:
    """Delete every report ``reporter`` filed, for Account deletion (#116).

    Call inside the deletion's transaction. Each open report is closed
    first, with one ``picture_report.close`` event naming rule
    ``reporter_deleted``; the create events stay (append-only). Returns
    how many rows it deleted.
    """
    reports = list(
        PictureReport.objects.select_for_update()
        .filter(reporter_id=reporter.pk)
        .order_by("pk")
    )
    for report in reports:
        if report.closed_at is None:
            close_locked(report, actor=actor, rule=RULE_REPORTER_DELETED)
    deleted, _ = PictureReport.objects.filter(
        pk__in=[report.pk for report in reports]
    ).delete()
    return int(deleted)


def close_locked(
    locked: PictureReport,
    *,
    actor: "_User | AnonymousUser | None",
    rule: str,
    reason: str = "",
) -> None:
    """Close a report row the caller holds ``FOR UPDATE``, with its event."""
    before = snapshot(locked, _CLOSED_FIELDS)
    locked.closed_at = timezone.now()
    locked.save(update_fields=_CLOSED_FIELDS)
    record_event(
        action=AuditAction.PICTURE_REPORT_CLOSE,
        target=locked,
        actor=actor,
        before=before,
        after={**snapshot(locked, _CLOSED_FIELDS), "rule": rule},
        reason=reason,
    )
