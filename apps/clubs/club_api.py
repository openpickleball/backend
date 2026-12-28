"""Club self-service at /api/v1/clubs (#230), through
``apps.clubs.club_self_service``.

- ``POST /clubs`` (``create_club``): an Account whose login address is
  verified (403 otherwise) creates a Club and is its only admin; 409
  past the per-Account limit. No MFA is needed.
- ``GET /clubs`` (``list_my_clubs``): the Clubs the signed-in Account
  is an admin of, each as ``get_club`` returns it, ordered by OPEN
  Code. No MFA is needed; no other admin is listed.
- ``GET /clubs/{code}`` (``get_club``): any signed-in Account reads a
  Club's public profile (OPEN Code, name, city, region). A Club a
  moderator took down (#888, ``apps.clubs.visibility``) is a 404 but for
  its own admins, whose changes to it are a 409.
- The operations with a Club code in the path that change the Club or
  list its admin data act for a Club admin: the profile change, admin
  invites, the admin list and removal, and the Club Organizer Grants.
  An Account without MFA gets 403 ``mfa_required`` before any database
  lookup, the same for every well-formed code (ADR 0043); a malformed
  code is already a 404 when ``PublicCodePath`` reads the path. Then the
  invite, the admin removal, and the grant changes need a recent
  two-factor step (``require_step_up``, #232, ADR 0057): an older one
  gets 403 ``reauthentication_required``, still before any lookup. A
  non-admin and an unknown or malformed code (or admin Player code, or
  granted Organizer code) all get the same 404.
- ``POST /clubs/{code}/reports`` (``report_club``, #888): any signed-in
  Account with a Player reports a shown Club to moderators, through
  ``apps.clubs.club_reports``, with its own ``ClubReportThrottle``.
- ``POST /clubs/invites/accept`` (``accept_club_invite``): the invited
  Account becomes an admin; every refusal is one 404.

A Club Role and a Club Organizer Grant give no authority to submit,
confirm, or change a match (ADR 0021): a grant is consent for a verified
Organizer to name the Club. The Club's grants to Partner Applications, at
``/clubs/{code}/application-grants``, are in ``apps.partners.club_api``
(#556). The invite has its own throttle,
``ClubInviteThrottle``, which replaces the router's Account throttle,
since each invite sends an email.
"""

from typing import Annotated

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import Http404, HttpRequest
from ninja import Router, Status
from ninja.errors import HttpError

from apps.clubs import club_self_service, self_service
from apps.clubs.api import INVITE_SENT_MESSAGE, _mfa_admin
from apps.clubs.club_reports import (
    ClubReportExists,
    ClubReportRefused,
    report_club,
)
from apps.clubs.models import Club, ClubReportReason, ClubRoleKind
from apps.clubs.schemas import (
    ClubAdminOut,
    ClubCreateIn,
    ClubInviteAcceptIn,
    ClubInviteIn,
    ClubInviteSentOut,
    ClubOrganizerGrantIn,
    ClubOrganizerGrantOut,
    ClubOut,
    ClubReportIn,
    ClubReportOut,
    ClubUpdateIn,
)
from apps.clubs.self_service import AddressNotVerified, NotFound
from apps.clubs.visibility import clubs_readable_by, shown_clubs
from apps.matches.api import request_account
from apps.public_ids.api import PublicCodePath, get_by_public_code
from apps.public_ids.codes import CodeType
from config.api_errors import ErrorResponse, model_validation_error
from config.auth import account_auth, require_step_up
from config.conflicts import Conflict, ConflictCode, conflict_responses
from config.throttling import (
    DAY,
    FixedWindowThrottle,
    Windows,
    account_bucket,
    account_throttle,
)

club_router = Router(tags=["clubs"], auth=account_auth, throttle=account_throttle)

ClubCode = Annotated[str, PublicCodePath(CodeType.CLUB)]
PlayerCode = Annotated[str, PublicCodePath(CodeType.PLAYER)]
OrganizerCode = Annotated[str, PublicCodePath(CodeType.ORGANIZER)]


class ClubInviteThrottle(FixedWindowThrottle):
    """Per-Account Club invites per day, from
    ``API_CLUB_INVITE_THROTTLE_PER_DAY``.

    One day window, counted by the Account's primary key, never its
    email. The rate is read on each request.
    """

    def bucket(self, request: HttpRequest) -> str | None:
        return account_bucket(request)

    def limits(self) -> Windows:
        return (("day", settings.API_CLUB_INVITE_THROTTLE_PER_DAY, DAY),)


class ClubReportThrottle(FixedWindowThrottle):
    """Per-Account Club reports per day, from
    ``API_CLUB_REPORT_THROTTLE_PER_DAY``, counted like
    ``ClubInviteThrottle``."""

    def bucket(self, request: HttpRequest) -> str | None:
        return account_bucket(request)

    def limits(self) -> Windows:
        return (("day", settings.API_CLUB_REPORT_THROTTLE_PER_DAY, DAY),)


def _club_out(club_id: int) -> ClubOut:
    """The Club for an admin of it, taken down or not."""
    club = Club.objects.filter(pk=club_id).first()
    if club is None:
        # The Club went meanwhile (a concurrent delete).
        raise Http404
    return _out(club)


def _out(club: Club) -> ClubOut:
    return ClubOut(
        club=club.public_code,
        name=club.name,
        city=club.city,
        region=club.region,
        taken_down=club.taken_down_at is not None,
    )


def _club_id(code: str) -> int:
    club = get_by_public_code(Club.objects.only("pk"), code)
    return int(club.pk)


@club_router.post(
    "",
    response={201: ClubOut, 403: ErrorResponse, 404: ErrorResponse, 409: ErrorResponse},
    operation_id="create_club",
    openapi_extra=conflict_responses(ConflictCode.CREATE_LIMIT),
)
def create_club(request: HttpRequest, payload: ClubCreateIn) -> Status[ClubOut]:
    """Create a Club, with you as its only admin.

    Your login address must be verified (403 otherwise). 409 when you are
    already an admin of as many Clubs as an Account may create. No MFA is
    needed to create one; every admin action on it needs MFA. A Club
    gives no authority to record matches: allow a verified Organizer to
    name it with `grant_club_organizer`.
    """
    account = request_account(request)
    try:
        club = club_self_service.create_club(
            actor=account, name=payload.name, city=payload.city, region=payload.region
        )
    except AddressNotVerified as error:
        raise HttpError(403, str(error)) from None
    except self_service.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    except NotFound:
        raise Http404 from None
    except DjangoValidationError as error:
        raise model_validation_error(error) from None
    return Status(201, _club_out(club.pk))


@club_router.get(
    "",
    response={200: list[ClubOut]},
    operation_id="list_my_clubs",
)
def list_my_clubs(request: HttpRequest) -> list[ClubOut]:
    """The Clubs you are an admin of.

    Each with what `get_club` returns: its OPEN Code, name, city, and
    region, and whether OPEN moderators took it down (`taken_down`).
    Ordered by OPEN Code. Empty when you are an admin of none.
    No other admin is listed. No MFA is needed to read the list; every
    admin action on a Club needs MFA. Being a Club admin gives no
    authority to record matches.
    """
    account = request_account(request)
    clubs = (
        Club.objects.filter(roles__account=account, roles__role=ClubRoleKind.ADMIN)
        .only("public_code", "name", "city", "region", "taken_down_at")
        .order_by("public_code")
    )
    return [_out(club) for club in clubs]


@club_router.post(
    "/invites/accept",
    response={200: ClubOut, 404: ErrorResponse, 409: ErrorResponse},
    operation_id="accept_club_invite",
    openapi_extra=conflict_responses(ConflictCode.ALREADY_ADMIN),
)
def accept_club_invite(request: HttpRequest, payload: ClubInviteAcceptIn) -> ClubOut:
    """Accept an invite to be a Club admin, with the key from its email.

    Sign in with the invited address, verified, and have a player
    profile. A key that is unknown, malformed, expired, already used, or
    for another address, an unverified address, an Account with no
    player, a Club OPEN moderators took down, and anyone else refused get
    the same 404. 409 when you are
    already an admin; the invite is used up then too.
    """
    account = request_account(request)
    try:
        role = club_self_service.accept_club_invite(payload.key, actor=account)
    except NotFound:
        raise Http404 from None
    except self_service.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    return _club_out(role.club_id)


@club_router.get(
    "/{code}",
    response={200: ClubOut, 404: ErrorResponse},
    operation_id="get_club",
)
def get_club(request: HttpRequest, code: ClubCode) -> ClubOut:
    """A Club's public profile: its OPEN Code, name, city, and region.

    For any signed-in Account. An unknown code gets 404, and so does a
    Club OPEN moderators took down, except for its own admins, who read it
    with `taken_down` true.
    """
    return _out(get_by_public_code(clubs_readable_by(request_account(request)), code))


@club_router.patch(
    "/{code}",
    response={200: ClubOut, 403: ErrorResponse, 404: ErrorResponse, 409: ErrorResponse},
    operation_id="update_club",
    openapi_extra=conflict_responses(
        ConflictCode.NAME_LOCKED, ConflictCode.CLUB_TAKEN_DOWN
    ),
)
def update_club(request: HttpRequest, code: ClubCode, payload: ClubUpdateIn) -> ClubOut:
    """Change the Club's name, city, or region. For a Club admin with MFA.

    A field left out or null is not changed. Anyone else, and an unknown
    code, gets the same 404. 409 for a new name once the Club's name is
    in use on OPEN, with one fixed text whatever the reason: OPEN staff
    rename it then. 409 too for a new name once OPEN moderators set it. The
    city and region may still change. 409 `club_taken_down` for any change
    while OPEN moderators have the Club taken down.
    """
    account = _mfa_admin(request)
    club_id = _club_id(code)
    try:
        club_self_service.update_club(
            club_id,
            actor=account,
            name=payload.name,
            city=payload.city,
            region=payload.region,
        )
    except NotFound:
        raise Http404 from None
    except self_service.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    except DjangoValidationError as error:
        raise model_validation_error(error) from None
    return _club_out(club_id)


@club_router.post(
    "/{code}/reports",
    response={201: ClubReportOut, 404: ErrorResponse, 409: ErrorResponse},
    operation_id="report_club",
    openapi_extra=conflict_responses(ConflictCode.REPORT_OPEN),
    throttle=ClubReportThrottle("club_report"),
)
def report_club_operation(
    request: HttpRequest, code: ClubCode, payload: ClubReportIn
) -> Status[ClubReportOut]:
    """Report a Club to OPEN Moderators.

    For a signed-in Account with a Player. 404 for an unknown Club, a Club
    OPEN moderators took down, and an Account with no Player; 409 while the
    Account's earlier report on it is open. Limited per Account to a few
    reports a day; past that the answer is 429 with a Retry-After header.
    The Club's admins never learn that it was reported, or by whom.
    """
    account = request_account(request)
    club = get_by_public_code(shown_clubs().only("public_code"), code)
    try:
        report = report_club(
            club.pk, actor=account, reason=ClubReportReason(payload.reason)
        )
    except ClubReportRefused:
        raise Http404 from None
    except ClubReportExists as error:
        raise Conflict(ConflictCode.REPORT_OPEN, str(error)) from None
    return Status(
        201,
        ClubReportOut(
            club=club.public_code,
            reason=ClubReportReason(report.reason),
            created_at=report.created_at,
        ),
    )


@club_router.post(
    "/{code}/invites",
    response={
        202: ClubInviteSentOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="invite_club_admin",
    openapi_extra=conflict_responses(
        ConflictCode.OPEN_INVITES_LIMIT, ConflictCode.CLUB_TAKEN_DOWN
    ),
    throttle=ClubInviteThrottle("club_invite"),
)
def invite_club_admin(
    request: HttpRequest, code: ClubCode, payload: ClubInviteIn
) -> Status[ClubInviteSentOut]:
    """Invite an email address to be an admin of the Club. For a Club
    admin with MFA.

    The answer is the same whether or not the address has an OPEN
    Account, is already an admin, or was invited before: an invite email
    with a link that works once goes to any address that is not an
    admin's, replacing an earlier invite to it. The invitee accepts
    while signed in with that address (`accept_club_invite`). 409 when
    the Club has too many open invites, or OPEN moderators took it down.
    Limited per Account to a number
    of invites a day; past that the answer is 429 with a Retry-After
    header.

    A two-factor step older than a few minutes gets 403
    `reauthentication_required`: confirm your two-factor method again
    (`auth/2fa/reauthenticate` with a code, or
    `auth/webauthn/reauthenticate` with a passkey), then retry.
    """
    account = _mfa_admin(request)
    require_step_up(request)
    club_id = _club_id(code)
    try:
        club_self_service.invite_admin(club_id, actor=account, email=payload.email)
    except NotFound:
        raise Http404 from None
    except self_service.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    return Status(202, ClubInviteSentOut(message=INVITE_SENT_MESSAGE))


@club_router.get(
    "/{code}/admins",
    response={200: list[ClubAdminOut], 403: ErrorResponse, 404: ErrorResponse},
    operation_id="list_club_admins",
)
def list_club_admins(request: HttpRequest, code: ClubCode) -> list[ClubAdminOut]:
    """The Club's admins. For a Club admin with MFA.

    Each with its player's OPEN Code and display name, and whether it is
    you. Never an email.
    """
    account = _mfa_admin(request)
    club_id = _club_id(code)
    try:
        admins = club_self_service.list_admins(club_id, actor=account)
    except NotFound:
        raise Http404 from None
    return [
        ClubAdminOut(
            player=admin.player, display_name=admin.display_name, you=admin.you
        )
        for admin in admins
    ]


@club_router.delete(
    "/{code}/admins/{player}",
    response={204: None, 403: ErrorResponse, 404: ErrorResponse, 409: ErrorResponse},
    operation_id="remove_club_admin",
    openapi_extra=conflict_responses(ConflictCode.LAST_ADMIN),
)
def remove_club_admin(
    request: HttpRequest, code: ClubCode, player: PlayerCode
) -> Status[None]:
    """Remove an admin, yourself included. For a Club admin with MFA.

    ``player`` is the admin's player OPEN Code; one that is not an admin
    of this Club gets the same 404 as an unknown code. 409 when it would
    leave the Club with no admin with two-factor authentication. The invites that admin sent to this
    Club stop working.

    A two-factor step older than a few minutes gets 403
    `reauthentication_required`: confirm your two-factor method again
    (`auth/2fa/reauthenticate` with a code, or
    `auth/webauthn/reauthenticate` with a passkey), then retry.
    """
    account = _mfa_admin(request)
    require_step_up(request)
    club_id = _club_id(code)
    try:
        club_self_service.remove_admin(club_id, player, actor=account)
    except NotFound:
        raise Http404 from None
    except self_service.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    return Status(204, None)


@club_router.get(
    "/{code}/organizer-grants",
    response={
        200: list[ClubOrganizerGrantOut],
        403: ErrorResponse,
        404: ErrorResponse,
    },
    operation_id="list_club_organizer_grants",
)
def list_club_organizer_grants(
    request: HttpRequest, code: ClubCode
) -> list[ClubOrganizerGrantOut]:
    """The Organizers the Club allows to name it on Events and matches.
    For a Club admin with MFA.

    Each by its OPEN Code, with when it was allowed, ordered by code.
    Never an Organizer's name.
    """
    account = _mfa_admin(request)
    club_id = _club_id(code)
    try:
        grants = club_self_service.list_grants(club_id, actor=account)
    except NotFound:
        raise Http404 from None
    return [
        ClubOrganizerGrantOut(organizer=grant.organizer, created_at=grant.created_at)
        for grant in grants
    ]


@club_router.post(
    "/{code}/organizer-grants",
    response={
        201: ClubOrganizerGrantOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="grant_club_organizer",
    openapi_extra=conflict_responses(
        ConflictCode.ALREADY_GRANTED, ConflictCode.CLUB_TAKEN_DOWN
    ),
)
def grant_club_organizer(
    request: HttpRequest, code: ClubCode, payload: ClubOrganizerGrantIn
) -> Status[ClubOrganizerGrantOut]:
    """Allow an Organizer to name the Club on its Events and matches. For
    a Club admin with MFA.

    The grant is consent, not trust: only a verified Organizer's matches
    count, and this changes nothing about verification. An unknown or
    malformed Organizer code gets the same 404 as an unknown Club. 409
    when the Club already allows it, or OPEN moderators took it down.

    A two-factor step older than a few minutes gets 403
    `reauthentication_required`: confirm your two-factor method again
    (`auth/2fa/reauthenticate` with a code, or
    `auth/webauthn/reauthenticate` with a passkey), then retry.
    """
    account = _mfa_admin(request)
    require_step_up(request)
    club_id = _club_id(code)
    try:
        grant = club_self_service.grant_organizer(
            club_id, payload.organizer, actor=account
        )
    except NotFound:
        raise Http404 from None
    except self_service.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    return Status(
        201,
        ClubOrganizerGrantOut(
            organizer=grant.organizer.public_code, created_at=grant.created_at
        ),
    )


@club_router.delete(
    "/{code}/organizer-grants/{organizer}",
    response={204: None, 403: ErrorResponse, 404: ErrorResponse},
    operation_id="remove_club_organizer_grant",
)
def remove_club_organizer_grant(
    request: HttpRequest, code: ClubCode, organizer: OrganizerCode
) -> Status[None]:
    """Stop allowing an Organizer to name the Club. For a Club admin with
    MFA.

    Events and matches already recorded keep the Club; a new Event or
    match naming it is refused from then on. An Organizer the Club does
    not allow gets the same 404 as an unknown code.

    A two-factor step older than a few minutes gets 403
    `reauthentication_required`: confirm your two-factor method again
    (`auth/2fa/reauthenticate` with a code, or
    `auth/webauthn/reauthenticate` with a passkey), then retry.
    """
    account = _mfa_admin(request)
    require_step_up(request)
    club_id = _club_id(code)
    try:
        club_self_service.remove_grant(club_id, organizer, actor=account)
    except NotFound:
        raise Http404 from None
    return Status(204, None)
