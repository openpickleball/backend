"""What a moderator may do to a Club (#888, ADR 0171): rename it, take it
down, and put it back.

Every function is for an actor ``may_moderate_club`` allows (an active
Account with ``clubs.moderate_club`` that is no admin of the Club), checked
again under the Club lock, and needs a reason. Each change records one Audit
Event with the reason, never the Club's name: a self-made Club may be named
after a person, and Audit Events are never erased.

- ``rename_club`` works whatever names the Club, taken down or not, and
  locks the name, so its admins cannot change it back.
- ``take_down_club`` hides the Club (``apps.clubs.visibility``) and closes
  its open Club Reports in the same transaction. Its admins, grants,
  invites, and stored links stay, for a put back.
- ``put_back_club`` shows it again. It undoes nothing else.

A rename and a take down tell the Club's admins by email (security notices,
``apps.clubs.notices``), which never say that anyone reported the Club. No
Match or rating changes. A moderator removes a Club's picture through
``apps.clubs.club_pictures`` (#885), and a take down leaves the reports of
it open.

Lock order: the Club (``FOR UPDATE``), then its report rows by id. Never
lock a Match, a Player, or a lineup while holding the Club: a submission
holds those before it waits for the Club
(``apps.matches.services.hold_direct_authority``).
"""

from typing import TYPE_CHECKING

from django.db import transaction
from django.utils import timezone

from apps.audit.admin_actions import REASON_MAX_LENGTH
from apps.audit.models import AuditAction
from apps.audit.services import record_event, snapshot
from apps.clubs.club_reports import (
    NotAllowedToModerate,
    close_open_club_reports,
    may_moderate_club,
)
from apps.clubs.models import Club
from apps.clubs.notices import CLUB, NoticeKind, SecurityNotice, schedule_notice

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

__all__ = [
    "NotAllowedToModerate",
    "may_moderate_club",
    "put_back_club",
    "rename_club",
    "take_down_club",
]

_REASON = f"Give a reason of at most {REASON_MAX_LENGTH} characters."
_TAKEN_DOWN = ["taken_down_at"]


def _checked_reason(club_id: int, actor: "_User", reason: str) -> str:
    """The trimmed reason. The actor check comes first, before any lock."""
    if not may_moderate_club(actor, club_id):
        raise NotAllowedToModerate
    reason = reason.strip()
    if not reason or len(reason) > REASON_MAX_LENGTH:
        raise ValueError(_REASON)
    return reason


def _locked_club(club_id: int, actor: "_User") -> Club:
    """The Club, locked, with the actor rule read again: an invite the
    actor accepted meanwhile made them its admin under the same lock."""
    club = Club.objects.select_for_update().get(pk=club_id)
    if not may_moderate_club(actor, club_id):
        raise NotAllowedToModerate
    return club


def _notify(kind: NoticeKind, club: Club) -> None:
    schedule_notice(
        SecurityNotice(kind=kind, scope=CLUB, scope_id=club.pk, code=club.public_code)
    )


def rename_club(club_id: int, *, actor: "_User", reason: str, name: str) -> bool:
    """Give the Club the name ``name`` and lock it; True when it changed.

    ``NotAllowedToModerate`` for an actor who may not, ``ValueError`` for a
    blank or too long reason, and ``ValidationError`` for a name the model
    refuses. The Club's own name again changes and records nothing.
    """
    reason = _checked_reason(club_id, actor, reason)
    with transaction.atomic():
        club = _locked_club(club_id, actor)
        old_name = club.name
        before = snapshot(club, ["name_locked"])
        club.name = name
        club.full_clean(exclude=["public_code", "city", "region"])
        if club.name == old_name:
            return False
        club.name_locked = True
        club.save(update_fields=["name", "name_locked"])
        newly_locked = not before["name_locked"]
        record_event(
            action=AuditAction.CLUB_RENAME,
            target=club,
            actor=actor,
            before=before if newly_locked else None,
            after={
                "fields": ["name"],
                **(snapshot(club, ["name_locked"]) if newly_locked else {}),
            },
            reason=reason,
        )
        _notify(NoticeKind.CLUB_RENAMED, club)
    return True


def take_down_club(club_id: int, *, actor: "_User", reason: str) -> bool:
    """Hide the Club and close its open reports; False when it is already
    taken down. Errors as in ``rename_club``."""
    reason = _checked_reason(club_id, actor, reason)
    with transaction.atomic():
        club = _locked_club(club_id, actor)
        if club.taken_down_at is not None:
            return False
        before = snapshot(club, _TAKEN_DOWN)
        club.taken_down_at = timezone.now()
        club.save(update_fields=_TAKEN_DOWN)
        record_event(
            action=AuditAction.CLUB_TAKE_DOWN,
            target=club,
            actor=actor,
            before=before,
            after=snapshot(club, _TAKEN_DOWN),
            reason=reason,
        )
        close_open_club_reports(club, actor=actor, reason=reason)
        _notify(NoticeKind.CLUB_TAKEN_DOWN, club)
    return True


def put_back_club(club_id: int, *, actor: "_User", reason: str) -> bool:
    """Show the Club again; False when it is not taken down. Sends no
    email. Errors as in ``rename_club``."""
    reason = _checked_reason(club_id, actor, reason)
    with transaction.atomic():
        club = _locked_club(club_id, actor)
        if club.taken_down_at is None:
            return False
        before = snapshot(club, _TAKEN_DOWN)
        club.taken_down_at = None
        club.save(update_fields=_TAKEN_DOWN)
        record_event(
            action=AuditAction.CLUB_PUT_BACK,
            target=club,
            actor=actor,
            before=before,
            after=snapshot(club, _TAKEN_DOWN),
            reason=reason,
        )
    return True
