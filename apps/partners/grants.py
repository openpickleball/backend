"""Organizer Application Grants through self-service (#231, ADR 0118).

An Organizer Application Grant lets an approved Partner Application
submit and change matches for the Organizer's Events while the Organizer
is verified (ADR 0021). Who may submit is security-sensitive (CLAUDE.md,
hard rule 8).

- ``list_organizer_applications``: the applications an Organizer owns
  and the ones it granted, each with its ``client_id``, its ``name``
  (shown here by the owner's decision on #231, an exception to the
  admin-only rule), the relation, the grant date, and the
  application's ``ApplicationStatus`` (#517). Nothing is filtered out:
  a suspended or revoked application, and its grant, stays listed so
  an admin can still remove the grant. For a member
  (either role) with MFA and no New Member Hold in force
  (``apps.matches.permissions.is_organizer_member``), verified or not.
- ``grant_application``: an admin member of a verified Organizer
  (``apps.clubs.self_service._admin_organizer``) grants an application
  by its ``client_id``. Only an application that may act now (approved,
  not suspended or revoked), out of the sandbox, and not owned by the
  Account that verified the Organizer can be granted; every other
  ``client_id``, unknown or malformed included, gets one fixed
  ``UnknownApplication`` that never says which rule refused it. One the
  Organizer already owns or granted is a ``Conflict``. It records one
  ``organizer_application_grant.add`` through ``save_access_row``, which
  also schedules the admins' security notice.
- ``remove_grant``: an admin member, verified or not, removes a grant.
  It records one ``organizer_application_grant.remove`` through
  ``delete_access_row``. Recorded matches stay; the application's next
  submission or change for the Organizer's Events is refused, since
  ``apps.matches.permissions`` reads grants from the database.
- ``organizers_for_application``: the Organizers an application acts for
  (its owner and each that granted it), for the partner's own list.

A refused actor gets ``NotFound`` before the application is read.

Lock order: the acting Account (``hold_active_account``), then the
Organizer ``FOR UPDATE`` (``_admin_organizer``), then the application
``FOR SHARE``, then the grant row. Approval and unsuspension lock the
owning Organizer before the application, revocation and suspension lock
only the application, and Account deletion locks Organizers before
applications, so all take Organizer before application.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from django.db import connection, transaction

from apps.audit.access import delete_access_row, save_access_row
from apps.clubs import self_service
from apps.clubs.models import Organizer
from apps.clubs.self_service import Conflict, _admin_organizer
from apps.matches.permissions import is_organizer_member
from apps.partners.models import OrganizerApplicationGrant, PartnerApplication
from apps.partners.registration import is_client_id
from config.conflicts import ConflictCode

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

__all__ = [
    "ALREADY_GRANTED_MESSAGE",
    "UNKNOWN_APPLICATION_MESSAGE",
    "ApplicationStatus",
    "ApplicationView",
    "Conflict",
    "NotFound",
    "OrganizerView",
    "Relation",
    "UnknownApplication",
    "application_status",
    "grant_application",
    "list_organizer_applications",
    "organizers_for_application",
    "remove_grant",
]

# Fixed texts, never a submitted value.
UNKNOWN_APPLICATION_MESSAGE: Final = (
    "No partner application with this client ID can be granted."
)
ALREADY_GRANTED_MESSAGE: Final = (
    "This organizer already owns or granted this partner application."
)


class NotFound(LookupError):
    """The Organizer or the grant is unknown, or the actor may not act on
    it. One answer for every cause: the API's 404."""


class UnknownApplication(ValueError):
    """The ``client_id`` names no application this Organizer may grant
    (the API's 422 on ``application``). Fixed text for every cause."""

    def __init__(self) -> None:
        super().__init__(UNKNOWN_APPLICATION_MESSAGE)


class Relation(StrEnum):
    """How an application acts for an Organizer: the Organizer owns it,
    or granted it an Organizer Application Grant."""

    OWNER = "owner"
    GRANT = "grant"


class ApplicationStatus(StrEnum):
    """Whether an application may act now (#517).

    ``revoked`` and ``suspended`` follow ``revoked_at`` and
    ``suspended_at``. ``active`` is ``PartnerApplication.is_approved``:
    approved, and out of the sandbox unless this is a sandbox
    deployment. ``pending`` is every other application, which may not
    act yet: never approved, its first approval pending or rejected, or
    an approved row still marked as a sandbox one outside a sandbox
    deployment.
    """

    PENDING = "pending"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    REVOKED = "revoked"


def application_status(application: PartnerApplication) -> ApplicationStatus:
    """The ``ApplicationStatus`` of ``application``, as loaded."""
    if application.revoked_at is not None:
        return ApplicationStatus.REVOKED
    if application.suspended_at is not None:
        return ApplicationStatus.SUSPENDED
    if application.is_approved:
        return ApplicationStatus.ACTIVE
    return ApplicationStatus.PENDING


@dataclass(frozen=True)
class ApplicationView:
    """An application as the Organizer's members see it."""

    application: str
    name: str
    relation: Relation
    status: ApplicationStatus
    granted_at: datetime | None


@dataclass(frozen=True)
class OrganizerView:
    """An Organizer as the application sees it: never its name."""

    organizer: str
    relation: Relation
    verified: bool
    granted_at: datetime | None


def list_organizer_applications(
    organizer_id: int, *, actor: "_User"
) -> list[ApplicationView]:
    """The applications the Organizer owns, then the ones it granted, each
    by ``client_id`` with its status, suspended and revoked ones
    included. ``NotFound`` unless ``actor`` is a member."""
    if not is_organizer_member(actor, organizer_id):
        raise NotFound
    owned = PartnerApplication.objects.filter(organizer_id=organizer_id).order_by(
        "client_id"
    )
    granted = (
        OrganizerApplicationGrant.objects.filter(organizer_id=organizer_id)
        .select_related("application")
        .order_by("application__client_id")
    )
    views = [
        ApplicationView(
            application=application.client_id,
            name=application.name,
            relation=Relation.OWNER,
            status=application_status(application),
            granted_at=None,
        )
        for application in owned
    ]
    views.extend(
        ApplicationView(
            application=grant.application.client_id,
            name=grant.application.name,
            relation=Relation.GRANT,
            status=application_status(grant.application),
            granted_at=grant.created_at,
        )
        for grant in granted
    )
    return views


def _hold_application(client_id: str) -> PartnerApplication | None:
    """The application with ``client_id``, its row held ``FOR SHARE``
    until the transaction ends, so a review or revocation waits for the
    grant and sees it. Django has no share modes, so this is raw SQL, as
    in ``apps.accounts.locks``."""
    table = connection.ops.quote_name(PartnerApplication._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT id FROM {table} WHERE client_id = %s FOR SHARE",  # noqa: S608 - table name from the model, value is a parameter
            [client_id],
        )
        row = cursor.fetchone()
    if row is None:
        return None
    return PartnerApplication.objects.filter(pk=row[0]).first()


def _may_be_granted(application: PartnerApplication, organizer: Organizer) -> bool:
    return (
        application.is_approved
        and not application.is_sandbox
        and application.user_id != organizer.verified_by_id
    )


def grant_application(
    organizer_id: int, client_id: str, *, actor: "_User"
) -> ApplicationView:
    """Grant the application with ``client_id`` for the Organizer.

    ``UnknownApplication`` for a malformed ``client_id`` before any query.
    ``NotFound`` unless ``actor`` is an admin of the verified Organizer.
    ``UnknownApplication`` for any application that may not be granted,
    and ``Conflict`` for one the Organizer already owns or granted.
    """
    if not is_client_id(client_id):
        raise UnknownApplication
    with transaction.atomic():
        try:
            organizer = _admin_organizer(organizer_id, actor)
        except self_service.NotFound:
            raise NotFound from None
        if not organizer.is_verified:
            raise NotFound
        application = _hold_application(client_id)
        if application is None:
            raise UnknownApplication
        if (
            application.organizer_id == organizer.pk
            or OrganizerApplicationGrant.objects.filter(
                organizer_id=organizer.pk, application_id=application.pk
            ).exists()
        ):
            raise Conflict(ConflictCode.ALREADY_GRANTED, ALREADY_GRANTED_MESSAGE)
        if not _may_be_granted(application, organizer):
            raise UnknownApplication
        grant = OrganizerApplicationGrant(organizer=organizer, application=application)
        save_access_row(grant, actor=actor)
    return ApplicationView(
        application=application.client_id,
        name=application.name,
        relation=Relation.GRANT,
        status=application_status(application),
        granted_at=grant.created_at,
    )


def remove_grant(organizer_id: int, client_id: str, *, actor: "_User") -> None:
    """Remove the Organizer's grant to the application with ``client_id``.

    ``NotFound`` unless ``actor`` is an admin of the Organizer (verified
    or not) and the grant exists; a malformed ``client_id`` is refused
    before any query.
    """
    if not is_client_id(client_id):
        raise NotFound
    with transaction.atomic():
        try:
            organizer = _admin_organizer(organizer_id, actor)
        except self_service.NotFound:
            raise NotFound from None
        grant = (
            OrganizerApplicationGrant.objects.select_for_update(of=("self",))
            .select_related("organizer", "application")
            .filter(organizer_id=organizer.pk, application__client_id=client_id)
            .first()
        )
        if grant is None:
            raise NotFound
        delete_access_row(grant, actor=actor)


def organizers_for_application(application: PartnerApplication) -> list[OrganizerView]:
    """The Organizer that owns ``application``, then each that granted it,
    by OPEN Code. Read from the database by the application's id."""
    owner_id = (
        PartnerApplication.objects.filter(pk=application.pk)
        .values_list("organizer_id", flat=True)
        .first()
    )
    views: list[OrganizerView] = []
    if owner_id is not None:
        owner = Organizer.objects.filter(pk=owner_id).first()
        if owner is not None:
            views.append(
                OrganizerView(
                    organizer=owner.public_code,
                    relation=Relation.OWNER,
                    verified=owner.is_verified,
                    granted_at=None,
                )
            )
    granted = (
        OrganizerApplicationGrant.objects.filter(application_id=application.pk)
        .select_related("organizer")
        .order_by("organizer__public_code")
    )
    views.extend(
        OrganizerView(
            organizer=grant.organizer.public_code,
            relation=Relation.GRANT,
            verified=grant.organizer.is_verified,
            granted_at=grant.created_at,
        )
        for grant in granted
    )
    return views
