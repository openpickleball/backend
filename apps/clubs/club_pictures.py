"""A Club's picture (#885, ADR 0172): a logo or a photo of the place.

An admin of the Club with two-factor authentication sets it
(``set_club_picture``), only while ``CLUB_PICTURES_ENABLED`` is on, the Club
is shown, and no moderator blocked its uploads. An admin removes it
(``remove_club_picture``), and a moderator removes it through an open report
(``moderator_remove_club_picture``), whatever the switch and also while the
Club is taken down. Everyone who can read the Club sees it.

A photo can show people, so the picture is treated as personal data: each
change records one Audit Event with the field name ``picture``, never the
key, the version, or the address. It belongs to the Club, so it stays when
the Account that uploaded it is deleted.

``apps.players.pictures`` checks and stores the file, and deletes a removed
one, as for a player's picture. Its sweep keeps each key a Club names.

Lock order: the acting Account (``FOR KEY SHARE``), then the Club (``FOR
UPDATE``), then its report rows by id.
"""

from typing import IO, TYPE_CHECKING, Final

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.accounts.locks import hold_active_account
from apps.audit.models import AuditAction
from apps.audit.services import record_event, snapshot
from apps.clubs.club_reports import NotAllowedToModerate, may_moderate_club
from apps.clubs.club_self_service import (
    CLUB_TAKEN_DOWN_MESSAGE,
    _admin_club,
    _is_club_admin,
)
from apps.clubs.models import Club, ClubPictureReport
from apps.clubs.notices import CLUB, NoticeKind, SecurityNotice, schedule_notice
from apps.clubs.self_service import Conflict, NotFound
from apps.players.pictures import (
    RULE_MODERATOR_BLOCKED,
    RULE_MODERATOR_REMOVED,
    PictureChanged,
    ReportClosed,
    new_picture,
    new_token,
    process_upload,
    queue_deletion,
)
from config.conflicts import ConflictCode

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser, _User

# Fixed texts, never a submitted value.
PICTURES_DISABLED_MESSAGE: Final = "Club pictures are not available."
PICTURE_UPLOAD_BLOCKED_MESSAGE: Final = (
    "OPEN moderators do not let this club upload a picture."
)
_PICTURE = ["picture_key", "picture_version"]
_CLOSED_FIELDS = ["closed_at"]


class ClubPicturesDisabled(PermissionError):
    """``CLUB_PICTURES_ENABLED`` is off. Fixed text."""

    def __init__(self) -> None:
        super().__init__(PICTURES_DISABLED_MESSAGE)


def club_pictures_enabled() -> bool:
    """Whether Club pictures are on (``CLUB_PICTURES_ENABLED``)."""
    return bool(settings.CLUB_PICTURES_ENABLED)


def picture_shown(club: Club) -> bool:
    """Whether ``club`` has a picture to show to an Account that may read
    the Club (``apps.clubs.visibility.clubs_readable_by``)."""
    return club_pictures_enabled() and bool(club.picture_version)


def picture_url(club: Club, size: int) -> str:
    """The app route that serves one size of the Club's picture."""
    return f"/api/v1/clubs/{club.public_code}/picture/{club.picture_version}/{size}"


def set_club_picture(club_id: int, *, actor: "_User", file: IO[bytes]) -> None:
    """Set the Club's picture from ``file``, replacing any.

    ``ClubPicturesDisabled`` while the switch is off, ``NotFound`` for an
    actor who is not an admin of the Club with MFA, ``Conflict`` while it is
    taken down or its uploads are blocked, ``PictureRefused`` for a file that
    is not an accepted picture, and ``PictureStorageError`` when the storage
    fails. Open reports stay open, so a replace never dodges one.
    """
    if not club_pictures_enabled():
        raise ClubPicturesDisabled
    # Read once with no lock, so a refused caller never costs a decode, and
    # again under the locks.
    found = Club.objects.filter(pk=club_id).first()
    if found is None or actor.pk is None or not _is_club_admin(actor.pk, found.pk):
        raise NotFound
    _refuse_upload(found)
    with new_picture(process_upload(file)) as key:
        club = _admin_club(club_id, actor)
        _refuse_upload(club)
        old_key = club.picture_key
        club.picture_key = key
        club.picture_version = new_token()
        club.save(update_fields=_PICTURE)
        if old_key:
            queue_deletion(old_key)
        record_event(
            action=AuditAction.CLUB_PICTURE_SET,
            target=club,
            actor=actor,
            after={"fields": ["picture"], "replaced": bool(old_key)},
        )


def _refuse_upload(club: Club) -> None:
    """Call only after the admin check, so nobody else learns either."""
    if club.taken_down_at is not None:
        raise Conflict(ConflictCode.CLUB_TAKEN_DOWN, CLUB_TAKEN_DOWN_MESSAGE)
    if club.picture_upload_blocked:
        raise Conflict(
            ConflictCode.PICTURE_UPLOAD_BLOCKED, PICTURE_UPLOAD_BLOCKED_MESSAGE
        )


def remove_club_picture(club_id: int, *, actor: "_User") -> bool:
    """Remove the Club's picture, as an admin of it; True when there was one.

    ``NotFound`` for an actor who is not an admin of the Club with MFA. Open
    reports stay open.
    """
    with transaction.atomic():
        club = _admin_club(club_id, actor)
        if not club.picture_key:
            return False
        _clear(club)
        record_event(
            action=AuditAction.CLUB_PICTURE_REMOVE,
            target=club,
            actor=actor,
            after={"fields": ["picture"], "by": "admin"},
        )
    return True


def moderator_remove_club_picture(
    *,
    report: ClubPictureReport,
    moderator: "_User | AnonymousUser",
    block_uploads: bool = False,
) -> bool:
    """Remove the current picture of the Club ``report`` is on, as a
    moderator, and optionally block further uploads; True when there was one.

    Closes every open Club Picture Report on the Club, and tells its admins
    of a removal, never of a report. With no picture now, ``block_uploads``
    still blocks and closes, and sends no email.

    ``NotAllowedToModerate`` for an actor ``may_moderate_club`` refuses,
    ``ReportClosed`` for a closed report,
    ``ClubPictureReport.DoesNotExist`` for one deleted meanwhile, and
    ``PictureChanged`` with no picture now and nothing to block.
    """
    club_id = report.club_id
    if moderator.pk is None or not may_moderate_club(moderator, club_id):
        raise NotAllowedToModerate
    with transaction.atomic():
        if not hold_active_account(moderator.pk):
            raise NotAllowedToModerate
        # A Club with a report cannot be deleted: none means both are gone.
        club = Club.objects.select_for_update().filter(pk=club_id).first()
        if club is None:
            raise ClubPictureReport.DoesNotExist
        # Read again: an invite accepted meanwhile makes the moderator an
        # admin of the Club under the same lock.
        if not may_moderate_club(moderator, club_id):
            raise NotAllowedToModerate
        open_reports = list(
            ClubPictureReport.objects.select_for_update()
            .filter(club_id=club_id, closed_at__isnull=True)
            .order_by("pk")
        )
        if report.pk not in {row.pk for row in open_reports}:
            ClubPictureReport.objects.only("pk").get(pk=report.pk)
            raise ReportClosed
        removed = bool(club.picture_key)
        if not removed and not block_uploads:
            raise PictureChanged
        if removed:
            _clear(club)
        if block_uploads and not club.picture_upload_blocked:
            club.picture_upload_blocked = True
            club.save(update_fields=["picture_upload_blocked"])
        rule = RULE_MODERATOR_REMOVED if removed else RULE_MODERATOR_BLOCKED
        for row in open_reports:
            close_locked_report(row, actor=moderator, rule=rule)
        # The row id under an *_id key, which the data export leaves out.
        details = {
            "report_id": report.pk,
            "upload_blocked": club.picture_upload_blocked,
        }
        if not removed:
            record_event(
                action=AuditAction.CLUB_PICTURE_BLOCK,
                target=club,
                actor=moderator,
                after={"fields": ["picture_upload_blocked"], **details},
            )
            return False
        record_event(
            action=AuditAction.CLUB_PICTURE_REMOVE,
            target=club,
            actor=moderator,
            after={"fields": ["picture"], "by": "moderator", **details},
        )
        schedule_notice(
            SecurityNotice(
                kind=NoticeKind.CLUB_PICTURE_BLOCKED
                if club.picture_upload_blocked
                else NoticeKind.CLUB_PICTURE_REMOVED,
                scope=CLUB,
                scope_id=club.pk,
                code=club.public_code,
            )
        )
    return True


def _clear(locked: Club) -> None:
    """Clear the picture of the locked Club and queue its objects."""
    key = locked.picture_key
    locked.picture_key = ""
    locked.picture_version = ""
    locked.save(update_fields=_PICTURE)
    queue_deletion(key)


def close_locked_report(
    locked: ClubPictureReport,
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
        action=AuditAction.CLUB_PICTURE_REPORT_CLOSE,
        target=locked,
        actor=actor,
        before=before,
        after={**snapshot(locked, _CLOSED_FIELDS), "rule": rule},
        reason=reason,
    )
