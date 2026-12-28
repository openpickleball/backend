"""Club Application Grants through self-service (#556, ADR 0128).

A Club Application Grant lets one Partner Application with direct
authority name the Club on the matches it submits with no Event. It
gives nothing else: no trust, no confirmation, no read of the Club but
its code and name (#654), and nothing on a match with an Event. Who may name a Club is
security-sensitive (CLAUDE.md, hard rule 8).

- ``list_club_applications``: the applications the Club grants, each with
  its ``client_id``, its ``name``, its ``ApplicationStatus``, and when it
  was granted. Nothing is filtered out: a suspended or revoked
  application stays listed, so an admin can still remove its grant.
- ``grant_club_application``: grants an application by its ``client_id``.
  Only one with direct authority now
  (``apps.matches.permissions.has_direct_authority``) and out of the
  sandbox can be granted: the grant is of no use to another, and
  moderators have checked the name of such an application, which the
  admin sees. Every other ``client_id``, unknown or malformed included,
  gets one fixed ``UnknownApplication`` that never says which rule
  refused it. One the Club already grants is a ``Conflict``, and so is every
  grant while the Club is taken down (#888).
- ``remove_club_grant``: removes a grant, whatever the application may do
  now. Recorded matches keep the Club; the application's next match that
  names it is refused.

Every function acts for a current Club admin with MFA
(``apps.clubs.club_self_service``); anyone else gets ``NotFound``, the
same as an unknown Club, before any application is read. The grant is the
Club's: it stays when the admin who made it leaves the Club or deletes
their Account. It also stays, and does nothing, while the application has no
direct authority or the Club is taken down (#888).

An add and a removal go through ``apps.audit.access``, which records one
Audit Event and schedules the notice to the Club's other admins.

Lock order: the acting Account, the Club ``FOR UPDATE`` (``_admin_club``),
the application ``FOR SHARE``, then the grant row.
``apps.matches.services.hold_direct_authority`` takes the Club, the
application, and the grant in the same order. While this module holds the
Club it must never lock a Match, a Player, or a lineup: a submission holds
those before it waits for the Club.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Final

from django.db import transaction
from django.db.models import QuerySet

from apps.audit.access import delete_access_row, save_access_row
from apps.clubs import self_service
from apps.clubs.club_self_service import (
    _admin_club,
    _is_club_admin,
    _shown_admin_club,
)
from apps.clubs.models import Club
from apps.clubs.visibility import shown_club_q
from apps.matches.permissions import has_direct_authority
from apps.partners.grants import (
    ApplicationStatus,
    Conflict,
    NotFound,
    UnknownApplication,
    _hold_application,
    application_status,
)
from apps.partners.models import ClubApplicationGrant, PartnerApplication
from apps.partners.registration import is_client_id
from config.conflicts import ConflictCode

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

__all__ = [
    "ALREADY_GRANTED_MESSAGE",
    "ClubApplicationView",
    "Conflict",
    "NotFound",
    "UnknownApplication",
    "clubs_for_application",
    "grant_club_application",
    "list_club_applications",
    "remove_club_grant",
]

# Fixed text, never a submitted value.
ALREADY_GRANTED_MESSAGE: Final = "This club already allows that partner application."


@dataclass(frozen=True)
class ClubApplicationView:
    """An application the Club grants, as the Club's admins see it."""

    application: str
    name: str
    status: ApplicationStatus
    granted_at: datetime


def _view(grant: ClubApplicationGrant) -> ClubApplicationView:
    return ClubApplicationView(
        application=grant.application.client_id,
        name=grant.application.name,
        status=application_status(grant.application),
        granted_at=grant.created_at,
    )


def _locked_club(club_id: int, actor: "_User") -> Club:
    """The Club, locked for its admin ``actor``, or ``NotFound``."""
    try:
        return _admin_club(club_id, actor)
    except self_service.NotFound:
        raise NotFound from None


def list_club_applications(
    club_id: int, *, actor: "_User"
) -> list[ClubApplicationView]:
    """The applications the Club grants, by ``client_id``, suspended and
    revoked ones included. ``NotFound`` unless ``actor`` is an admin of
    the Club with MFA. Takes no lock."""
    if actor.pk is None or not _is_club_admin(actor.pk, club_id):
        raise NotFound
    return [
        _view(grant)
        for grant in ClubApplicationGrant.objects.filter(club_id=club_id)
        .select_related("application")
        .order_by("application__client_id")
    ]


def clubs_for_application(
    application: PartnerApplication,
) -> QuerySet[ClubApplicationGrant]:
    """The grants ``application`` holds, with their Clubs, by the Club's
    OPEN Code. Read live by the application's id; listed whether or not
    the application has direct authority now. A taken-down Club is left
    out (#888)."""
    return (
        ClubApplicationGrant.objects.filter(
            shown_club_q("club__"), application_id=application.pk
        )
        .select_related("club")
        .order_by("club__public_code")
    )


def grant_club_application(
    club_id: int, client_id: str, *, actor: "_User"
) -> ClubApplicationView:
    """Let the application with ``client_id`` name the Club on its direct
    matches.

    ``UnknownApplication`` for a malformed ``client_id`` before any query.
    ``NotFound`` unless ``actor`` is an admin of the Club with MFA.
    ``Conflict`` for an application the Club already grants, or while the
    Club is taken down (#888), and
    ``UnknownApplication`` for any other that may not be granted.
    """
    if not is_client_id(client_id):
        raise UnknownApplication
    with transaction.atomic():
        try:
            club = _shown_admin_club(club_id, actor)
        except self_service.NotFound:
            raise NotFound from None
        application = _hold_application(client_id)
        if application is None:
            raise UnknownApplication
        if ClubApplicationGrant.objects.filter(
            club_id=club.pk, application_id=application.pk
        ).exists():
            raise Conflict(ConflictCode.ALREADY_GRANTED, ALREADY_GRANTED_MESSAGE)
        if application.is_sandbox or not has_direct_authority(application):
            raise UnknownApplication
        grant = ClubApplicationGrant(club=club, application=application)
        save_access_row(grant, actor=actor)
    return _view(grant)


def remove_club_grant(club_id: int, client_id: str, *, actor: "_User") -> None:
    """Stop letting the application with ``client_id`` name the Club.

    ``NotFound`` unless ``actor`` is an admin of the Club with MFA and the
    grant exists; a malformed ``client_id`` is refused before any query.
    """
    if not is_client_id(client_id):
        raise NotFound
    with transaction.atomic():
        club = _locked_club(club_id, actor)
        grant = (
            ClubApplicationGrant.objects.select_for_update(of=("self",))
            .select_related("club", "application")
            .filter(club_id=club.pk, application__client_id=client_id)
            .first()
        )
        if grant is None:
            raise NotFound
        delete_access_row(grant, actor=actor)
