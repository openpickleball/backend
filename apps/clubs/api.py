"""Reporting an Organizer to OPEN Moderators, at /api/v1/organizers/ (#271),
and the signed-in Account's own Organizer memberships, at
/api/v1/organizer/organizers (#301, ADR 0050).

A signed-in Account with a Player reports a verified Organizer with one
of the fixed reasons, through ``apps.clubs.reports.report_organizer``.
Every refusal (an unknown or malformed code, an unverified Organizer, an
Account with no Player) gets the same 404 as an unknown code (ADR 0008,
ADR 0015), so the answer never says whether an Organizer exists or is
verified. A second open report by the same Account gets 409.

The operation has its own throttle, ``OrganizerReportThrottle``, which
replaces the router's Account throttle (ADR 0030): a report never counts
against the Account's budget for other operations.

``organizer_router`` (mounted at /api/v1/organizer/, beside the Event and
results file operations) lists the Organizers the signed-in Account is a
member of, verified or not, each with its OPEN Code, name, verified
state, whether a verification request is open, and the Account's own
role. It reads only the Account's own membership rows, so it never names
another member.

Organizer self-service (#229, ADR 0054), also on ``organizer_router``,
through ``apps.clubs.self_service``:

- ``POST /organizer/organizers`` (``create_organizer``): an Account whose
  login address is verified (403 otherwise) creates an unverified
  Organizer and is its only admin; 409 past the per-Account limit.
- The operations with an Organizer code in the path, except the Club
  grant list below, act for an admin member: rename, invites, the member
  list, a member's role and removal, the verification request, the public
  listing, and the close (#889). An Account without MFA gets 403 ``mfa_required`` before any database
  lookup, the same for every well-formed code (ADR 0043); a malformed code is already a 404 when
  ``PublicCodePath`` reads the path. Then the invite, a member's role
  and removal, the verification request (made, updated, or withdrawn),
  and the close need a recent two-factor step (``require_step_up``, #232,
  ADR 0057): an older one gets 403 ``reauthentication_required``, still before any
  lookup. A non-member, a match manager, and an unknown or malformed code
  (or member Player code) all get the same 404.
- ``POST /organizer/invites/accept`` (``accept_organizer_invite``): the
  invited Account joins; every refusal is one 404.

The invite has its own throttle, ``OrganizerInviteThrottle``, which
replaces the router's Account throttle, since each invite sends an email.

``GET /organizer/organizers/{code}/club-grants``
(``list_organizer_club_grants``, #230) lists the Clubs that allow the
Organizer to name them, for a member with MFA, admin or match manager
(#776). The MFA 403 comes first, as above; then a non-member, a member
with a New Member Hold in force, and an unknown or malformed code all get
the same 404.
Club self-service itself is in ``apps.clubs.club_api``.

The automated evidence checks (#373, ADR 0064), by the admin rules above
and with no step-up (they change nothing about who may act):
``GET /organizer/organizers/{code}/verification-request``
(``get_organizer_verification_request``) reads the open request's form
(#470), whether it names a website and the host the domain check uses,
the domain token, the fixed publishing instructions, and the check
states, never the per-link results or anything only a moderator sees;
``POST .../verification-request/checks``
(``check_organizer_verification_request``) queues the checks again. It
keeps the router's Account throttle and counts
``OrganizerVerificationCheckThrottle``, per Organizer per hour, then
``AccountVerificationCheckThrottle``, per Account per hour (#889), itself
after the admin check, so a refused caller spends nothing. An Organizer
with no open request is the same 404 as a non-member. The answer also
holds a moderator's open question (#394), its note and dates.

``PATCH /organizer/organizers/{code}/verification-request``
(``update_organizer_verification_request``, #394) answers a moderator's
question by sending the whole form again: MFA, then the step-up, then an
unknown Club's 422, then the admin check (one 404), then the two check
throttles (shared with the checks operation), and 409 when no question is
open. A new website or new event links reset the check states, and the checks run again after commit.

``DELETE /organizer/organizers/{code}/verification-request``
(``withdraw_organizer_verification_request``, #687) closes the open
request for any admin member, by the same order (MFA, the step-up, then
the lookup), and 404 when none is open. Since a new request can follow at
once, ``request_organizer_verification`` counts
``OrganizerVerificationRequestThrottle``, per Organizer per day, then
``AccountVerificationRequestThrottle``, per Account per day (#889), itself,
after the unknown Club's 422, the admin check, and the 409s, so a request
refused there spends nothing.

``POST /organizer/organizers/{code}/close`` (``close_organizer``, #889)
closes an Organizer that is not in use, for good, by the same order (MFA,
the step-up, then the lookup). It answers 409 with a code for each reason
it cannot be closed: ``already_verified``, ``request_open``,
``organizer_has_events``, or ``organizer_owns_application``.

The public listing on openpb.org (#539, ADR 0124):
``PUT /organizer/organizers/{code}/listing`` (``set_organizer_listing``)
turns it on or off for an admin member, by the same rules and order (MFA,
then the lookup, no step-up: it changes no one's authority). Turning it
on also needs a verified Organizer (409 ``listing_unverified``) and an
admin aged 18 or older (409 ``listing_age``). ``GET /organizers/listing``
(``list_listed_organizers``, on ``router``) is public: no sign-in, only
the per client IP throttle, ``Cache-Control: public, max-age=300``
(``private`` when middleware adds a cookie, ``config.cookie_cache``), and
each listed, verified Organizer's OPEN Code and name only, by name.
Browsers on openpb.org read it cross-origin (``apps.clubs.cors``).
"""

import math
from functools import partial
from typing import TYPE_CHECKING, Annotated, NoReturn

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.http import Http404, HttpRequest, HttpResponse
from django.utils.cache import patch_cache_control
from ninja import Router, Status
from ninja.errors import HttpError, Throttled
from ninja.errors import ValidationError as NinjaValidationError

from apps.accounts.mfa import has_mfa
from apps.clubs import self_service
from apps.clubs.models import (
    CheckState,
    MemberRole,
    Organizer,
    OrganizerMember,
    OrganizerReportReason,
    OrganizerVerificationRequest,
    SubmissionMethod,
    listed_organizers,
)
from apps.clubs.reports import ReportExists, ReportRefused, report_organizer
from apps.clubs.schemas import (
    ListedOrganizerOut,
    OrganizerClubGrantOut,
    OrganizerCreateIn,
    OrganizerInviteAcceptIn,
    OrganizerInviteIn,
    OrganizerInviteOut,
    OrganizerInviteSentOut,
    OrganizerListingIn,
    OrganizerMemberOut,
    OrganizerMemberRoleIn,
    OrganizerMembershipOut,
    OrganizerReportIn,
    OrganizerReportOut,
    OrganizerTrialOut,
    OrganizerUpdateIn,
    OrganizerVerificationChecksOut,
    OrganizerVerificationFormOut,
    OrganizerVerificationQuestionOut,
    OrganizerVerificationRequestIn,
    OrganizerVerificationRequestOut,
)
from apps.clubs.verification_checks import (
    DNS_RECORD_NAME,
    WELL_KNOWN_PATH,
    expected_value,
    queue_checks,
)
from apps.clubs.verification_questions import answer_by
from apps.clubs.visibility import shown_clubs
from apps.clubs.website_host import stored_website_host
from apps.matches.api import request_account
from apps.public_ids.api import PublicCodePath, get_by_public_code
from apps.public_ids.codes import CodeType
from config.api_errors import ErrorResponse, model_validation_error
from config.auth import MFARequired, account_auth, require_step_up
from config.conflicts import Conflict, ConflictCode, conflict_responses
from config.throttling import (
    DAY,
    ClientIPThrottle,
    FixedWindowThrottle,
    Windows,
    account_bucket,
    account_throttle,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

router = Router(tags=["organizers"], auth=account_auth, throttle=account_throttle)
organizer_router = Router(
    tags=["organizers"], auth=account_auth, throttle=account_throttle
)

OrganizerCode = Annotated[str, PublicCodePath(CodeType.ORGANIZER)]
HOUR = 60 * 60
# The public listing's shared cache time (#539, ADR 0124).
LISTING_CACHE_SECONDS = 300
PlayerCode = Annotated[str, PublicCodePath(CodeType.PLAYER)]

# Fixed text, never a submitted value.
EXISTS_MESSAGE = "You already have an open report on this organizer."
INVITE_SENT_MESSAGE = "If the address can be invited, an invite email is on its way."


class OrganizerInviteThrottle(FixedWindowThrottle):
    """Per-Account invites per day, from ``API_ORGANIZER_INVITE_THROTTLE_PER_DAY``.

    One day window, counted by the Account's primary key, never its
    email. The rate is read on each request.
    """

    def bucket(self, request: HttpRequest) -> str | None:
        return account_bucket(request)

    def limits(self) -> Windows:
        return (("day", settings.API_ORGANIZER_INVITE_THROTTLE_PER_DAY, DAY),)


class OrganizerReportThrottle(FixedWindowThrottle):
    """Per-Account reports per day, from ``API_ORGANIZER_REPORT_THROTTLE_PER_DAY``.

    One day window, counted by the Account's primary key, never its
    email. The rate is read on each request.
    """

    def bucket(self, request: HttpRequest) -> str | None:
        return account_bucket(request)

    def limits(self) -> Windows:
        return (("day", settings.API_ORGANIZER_REPORT_THROTTLE_PER_DAY, DAY),)


@router.post(
    "/{code}/reports",
    response={201: OrganizerReportOut, 404: ErrorResponse, 409: ErrorResponse},
    operation_id="report_organizer",
    openapi_extra=conflict_responses(ConflictCode.REPORT_OPEN),
    throttle=OrganizerReportThrottle("organizer_report"),
)
def report_organizer_operation(
    request: HttpRequest, code: OrganizerCode, payload: OrganizerReportIn
) -> Status[OrganizerReportOut]:
    """Report a verified Organizer to OPEN Moderators.

    For a signed-in Account with a Player. 404 for an Organizer that is
    unknown or not verified, and for an Account with no Player; 409 while
    the Account's earlier report on it is open. Limited per Account to a
    few reports a day; past that the answer is 429 with a Retry-After
    header. The Organizer never learns who reported it.
    """
    account = request_account(request)
    organizer = get_by_public_code(Organizer.objects.only("pk"), code)
    try:
        report = report_organizer(
            organizer.pk, actor=account, reason=OrganizerReportReason(payload.reason)
        )
    except ReportRefused:
        raise Http404 from None
    except ReportExists:
        raise Conflict(ConflictCode.REPORT_OPEN, EXISTS_MESSAGE) from None
    return Status(
        201,
        OrganizerReportOut(
            organizer=organizer.public_code,
            reason=OrganizerReportReason(report.reason),
            created_at=report.created_at,
        ),
    )


@router.get(
    "/listing",
    response={200: list[ListedOrganizerOut]},
    auth=None,
    throttle=ClientIPThrottle("list_listed_organizers"),
    operation_id="list_listed_organizers",
    url_name="list_listed_organizers",
)
def list_listed_organizers(
    request: HttpRequest, response: HttpResponse
) -> list[ListedOrganizerOut]:
    """The Organizers listed on openpb.org.

    Public: no sign-in. For the openpb.org site, which reads it from the
    browser. Only Organizers an admin aged 18 or older listed, and only
    while they are verified. Each is its OPEN Code and name, nothing
    else, ordered by name (case ignored), then OPEN Code: no order by
    match volume, evidence, or anything else. Cached for five minutes.
    """
    # On the 200 only (the temporal response): a 429 or an error answer
    # must never be cached publicly.
    patch_cache_control(response, public=True, max_age=LISTING_CACHE_SECONDS)
    return [
        ListedOrganizerOut(organizer=organizer.public_code, name=organizer.name)
        for organizer in listed_organizers().only("public_code", "name")
    ]


@organizer_router.get(
    "/organizers",
    response={200: list[OrganizerMembershipOut]},
    operation_id="list_my_organizers",
)
def list_my_organizers(request: HttpRequest) -> list[OrganizerMembershipOut]:
    """The Organizers the signed-in Account is a member of.

    Verified or not, each with its OPEN Code (the value an Event create
    takes as ``organizer``), its name, whether it is verified, and the
    Account's own role there. Ordered by OPEN Code. Empty for an Account
    with no memberships. No other member is listed. ``verified`` is the
    Organizer's state: acting for a verified Organizer also needs MFA on
    the Account (ADR 0043). ``in_trial`` and ``trial`` show the verified
    Organizer's trial and its progress (#371, ADR 0064).
    """
    account = request_account(request)
    return _memberships(account)


def _memberships(
    account: "_User", organizer_id: int | None = None
) -> list[OrganizerMembershipOut]:
    """The Account's own memberships, ordered by OPEN Code, or only the one
    at ``organizer_id``."""
    memberships = OrganizerMember.objects.filter(account=account)
    if organizer_id is not None:
        memberships = memberships.filter(organizer_id=organizer_id)
    rows = (
        memberships.select_related("organizer")
        .only(
            "role",
            "organizer__public_code",
            "organizer__name",
            "organizer__verified_at",
            "organizer__trial_ended_at",
            "organizer__trial_days",
            "organizer__listed",
        )
        .annotate(
            verification_requested=Exists(
                OrganizerVerificationRequest.objects.filter(
                    organizer_id=OuterRef("organizer_id"), closed_at__isnull=True
                )
            )
        )
        .order_by("organizer__public_code")
    )
    return [
        OrganizerMembershipOut(
            organizer=membership.organizer.public_code,
            name=membership.organizer.name,
            verified=membership.organizer.is_verified,
            verification_requested=membership.verification_requested,
            role=MemberRole(membership.role),
            in_trial=membership.organizer.in_trial,
            trial=OrganizerTrialOut.for_organizer(membership.organizer),
            listed=membership.organizer.listed,
        )
        for membership in rows
    ]


def _membership(account: "_User", organizer_id: int) -> OrganizerMembershipOut:
    found = _memberships(account, organizer_id)
    if not found:
        # The membership went meanwhile (a concurrent removal).
        raise Http404
    return found[0]


def _mfa_admin(request: HttpRequest) -> "_User":
    """The signed-in Account, or 403 ``mfa_required`` without a method.

    Runs before any database lookup, so the answer is the same for every
    well-formed code (a malformed one is a 404 from ``PublicCodePath``).
    ``account_auth`` already refused a session that did not pass MFA for
    an Account that has a method.
    """
    account = request_account(request)
    if not has_mfa(account):
        raise MFARequired
    return account


def _organizer_id(code: str) -> int:
    organizer = get_by_public_code(Organizer.objects.only("pk"), code)
    return int(organizer.pk)


@organizer_router.post(
    "/organizers",
    response={
        201: OrganizerMembershipOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="create_organizer",
    openapi_extra=conflict_responses(ConflictCode.CREATE_LIMIT),
)
def create_organizer_operation(
    request: HttpRequest, payload: OrganizerCreateIn
) -> Status[OrganizerMembershipOut]:
    """Create an Organizer, with you as its only admin.

    Your login address must be verified (403 otherwise). The Organizer
    starts unverified: it cannot record counted matches or manage Events
    until an OPEN moderator verifies it (ask with
    `request_organizer_verification`). 409 when you are already an admin
    of as many Organizers as an Account may create. No MFA is needed to
    create one; every admin action on it needs MFA.
    """
    account = request_account(request)
    try:
        organizer = self_service.create_organizer(actor=account, name=payload.name)
    except self_service.AddressNotVerified as error:
        raise HttpError(403, str(error)) from None
    except self_service.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    except self_service.NotFound:
        raise Http404 from None
    except DjangoValidationError as error:
        raise model_validation_error(error) from None
    return Status(201, _membership(account, organizer.pk))


@organizer_router.patch(
    "/organizers/{code}",
    response={
        200: OrganizerMembershipOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="update_organizer",
    openapi_extra=conflict_responses(ConflictCode.NAME_LOCKED),
)
def update_organizer(
    request: HttpRequest, code: OrganizerCode, payload: OrganizerUpdateIn
) -> OrganizerMembershipOut:
    """Change the Organizer's name. For an admin member with MFA.

    Anyone else, and an unknown code, gets the same 404. 409 while the
    Organizer is verified: a moderator verified it under its name, so a
    moderator unverifies it first, or staff rename it.
    """
    account = _mfa_admin(request)
    organizer_id = _organizer_id(code)
    try:
        self_service.rename_organizer(organizer_id, actor=account, name=payload.name)
    except self_service.NotFound:
        raise Http404 from None
    except self_service.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    except DjangoValidationError as error:
        raise model_validation_error(error) from None
    return _membership(account, organizer_id)


@organizer_router.put(
    "/organizers/{code}/listing",
    response={
        200: OrganizerMembershipOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="set_organizer_listing",
    openapi_extra=conflict_responses(
        ConflictCode.LISTING_UNVERIFIED, ConflictCode.LISTING_AGE
    ),
)
def set_organizer_listing(
    request: HttpRequest, code: OrganizerCode, payload: OrganizerListingIn
) -> OrganizerMembershipOut:
    """List the Organizer on openpb.org, or take it off. For an admin
    member with MFA.

    Listing shows the Organizer's name and OPEN Code to anyone, on the
    public listing, while it is verified. Anyone else, and an unknown
    code, gets the same 404. Turning it on needs a verified Organizer
    (409 ``listing_unverified``) and an admin aged 18 or older (409
    ``listing_age``), checked every time. Any admin member turns it off.
    """
    account = _mfa_admin(request)
    organizer_id = _organizer_id(code)
    try:
        self_service.set_listing(organizer_id, actor=account, listed=payload.listed)
    except self_service.NotFound:
        raise Http404 from None
    except self_service.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    return _membership(account, organizer_id)


@organizer_router.post(
    "/organizers/{code}/invites",
    response={
        202: OrganizerInviteSentOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="invite_organizer_member",
    openapi_extra=conflict_responses(ConflictCode.OPEN_INVITES_LIMIT),
    throttle=OrganizerInviteThrottle("organizer_invite"),
)
def invite_organizer_member(
    request: HttpRequest, code: OrganizerCode, payload: OrganizerInviteIn
) -> Status[OrganizerInviteSentOut]:
    """Invite an email address to act for the Organizer, as admin or
    match manager. For an admin member with MFA.

    The answer is the same whether or not the address has an OPEN
    Account, is already a member, or was invited before: an invite email
    with a link that works once goes to any address that is not a
    member's, replacing an earlier invite to it. An invite to any
    address is listed (`list_organizer_invites`) and counts as an open
    invite. The invitee accepts while signed in with that address
    (`accept_organizer_invite`). 409
    when the Organizer has too many open invites. Limited per Account to
    a number of invites a day; past that the answer is 429 with a
    Retry-After header.

    A two-factor step older than a few minutes gets 403
    `reauthentication_required`: confirm your two-factor method again
    (`auth/2fa/reauthenticate` with a code, or
    `auth/webauthn/reauthenticate` with a passkey), then retry.
    """
    account = _mfa_admin(request)
    require_step_up(request)
    organizer_id = _organizer_id(code)
    try:
        self_service.invite_member(
            organizer_id, actor=account, email=payload.email, role=payload.role
        )
    except self_service.NotFound:
        raise Http404 from None
    except self_service.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    return Status(202, OrganizerInviteSentOut(message=INVITE_SENT_MESSAGE))


@organizer_router.get(
    "/organizers/{code}/invites",
    response={200: list[OrganizerInviteOut], 403: ErrorResponse, 404: ErrorResponse},
    operation_id="list_organizer_invites",
)
def list_organizer_invites(
    request: HttpRequest, code: OrganizerCode
) -> list[OrganizerInviteOut]:
    """The Organizer's open invites, newest first. For an admin member
    with MFA.

    Each with the role it gives, who sent it, and when it expires, whoever
    sent it. It never shows the invited address. An invite to an address
    that is already a member's is listed like any other. An invite that
    was accepted, was canceled, or has expired is not listed.
    """
    account = _mfa_admin(request)
    organizer_id = _organizer_id(code)
    try:
        invites = self_service.list_invites(organizer_id, actor=account)
    except self_service.NotFound:
        raise Http404 from None
    return [
        OrganizerInviteOut(
            invite=invite.invite,
            role=invite.role,
            invited_by=invite.invited_by,
            invited_by_name=invite.invited_by_name,
            you=invite.you,
            created_at=invite.created_at,
            expires_at=invite.expires_at,
        )
        for invite in invites
    ]


@organizer_router.delete(
    "/organizers/{code}/invites/{invite}",
    response={204: None, 403: ErrorResponse, 404: ErrorResponse},
    operation_id="cancel_organizer_invite",
)
def cancel_organizer_invite(
    request: HttpRequest, code: OrganizerCode, invite: str
) -> Status[None]:
    """Cancel an open invite, whoever sent it. For an admin member with
    MFA.

    ``invite`` is the value `list_organizer_invites` gives. The link in
    its email stops working at once. An invite that is unknown, expired,
    already used, or another Organizer's gets the same 404 as an unknown
    code.

    A two-factor step older than a few minutes gets 403
    `reauthentication_required`: confirm your two-factor method again
    (`auth/2fa/reauthenticate` with a code, or
    `auth/webauthn/reauthenticate` with a passkey), then retry.
    """
    account = _mfa_admin(request)
    require_step_up(request)
    organizer_id = _organizer_id(code)
    try:
        self_service.cancel_invite(organizer_id, invite, actor=account)
    except self_service.NotFound:
        raise Http404 from None
    return Status(204, None)


@organizer_router.post(
    "/invites/accept",
    response={200: OrganizerMembershipOut, 404: ErrorResponse, 409: ErrorResponse},
    operation_id="accept_organizer_invite",
    openapi_extra=conflict_responses(ConflictCode.ALREADY_MEMBER),
)
def accept_organizer_invite(
    request: HttpRequest, payload: OrganizerInviteAcceptIn
) -> OrganizerMembershipOut:
    """Accept an invite to act for an Organizer, with the key from its email.

    Sign in with the invited address, verified, and have a player
    profile. A key that is unknown, malformed, expired, already used, or
    for another address, an unverified address, an Account with no
    player, and anyone else refused get the same 404. 409 when you are
    already a member; the invite is used up then too.
    """
    account = request_account(request)
    try:
        membership = self_service.accept_invite(payload.key, actor=account)
    except self_service.NotFound:
        raise Http404 from None
    except self_service.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    return _membership(account, membership.organizer_id)


@organizer_router.get(
    "/organizers/{code}/members",
    response={200: list[OrganizerMemberOut], 403: ErrorResponse, 404: ErrorResponse},
    operation_id="list_organizer_members",
)
def list_organizer_members(
    request: HttpRequest, code: OrganizerCode
) -> list[OrganizerMemberOut]:
    """The Organizer's members. For an admin member with MFA.

    Each with its player's OPEN Code and display name, its role, and
    whether it is you; admins first. Never an email.
    """
    account = _mfa_admin(request)
    organizer_id = _organizer_id(code)
    try:
        members = self_service.list_members(organizer_id, actor=account)
    except self_service.NotFound:
        raise Http404 from None
    return [_member_out(member) for member in members]


def _member_out(member: self_service.MemberView) -> OrganizerMemberOut:
    return OrganizerMemberOut(
        player=member.player,
        display_name=member.display_name,
        role=member.role,
        you=member.you,
    )


@organizer_router.patch(
    "/organizers/{code}/members/{player}",
    response={
        200: OrganizerMemberOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="change_organizer_member_role",
    openapi_extra=conflict_responses(
        ConflictCode.LAST_ADMIN, ConflictCode.ADMIN_ACCOUNT_REFUSED
    ),
)
def change_organizer_member_role(
    request: HttpRequest,
    code: OrganizerCode,
    player: PlayerCode,
    payload: OrganizerMemberRoleIn,
) -> OrganizerMemberOut:
    """Change a member's role. For an admin member with MFA.

    ``player`` is the member's player OPEN Code; one that is not a member
    of this Organizer gets the same 404 as an unknown code. 409 when it
    would leave the Organizer with no admin with two-factor
    authentication.

    When an admin stops being one, each approved application of this
    Organizer that they registered is suspended, until a moderator lifts
    it.

    A two-factor step older than a few minutes gets 403
    `reauthentication_required`: confirm your two-factor method again
    (`auth/2fa/reauthenticate` with a code, or
    `auth/webauthn/reauthenticate` with a passkey), then retry.
    """
    account = _mfa_admin(request)
    require_step_up(request)
    organizer_id = _organizer_id(code)
    try:
        changed = self_service.change_member_role(
            organizer_id, player, actor=account, role=payload.role
        )
    except self_service.NotFound:
        raise Http404 from None
    except self_service.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    return _member_out(changed)


@organizer_router.delete(
    "/organizers/{code}/members/{player}",
    response={204: None, 403: ErrorResponse, 404: ErrorResponse, 409: ErrorResponse},
    operation_id="remove_organizer_member",
    openapi_extra=conflict_responses(ConflictCode.LAST_ADMIN),
)
def remove_organizer_member(
    request: HttpRequest, code: OrganizerCode, player: PlayerCode
) -> Status[None]:
    """Remove a member, yourself included. For an admin member with MFA.

    ``player`` is the member's player OPEN Code; one that is not a member
    of this Organizer gets the same 404 as an unknown code. 409 when it
    would leave the Organizer with no admin with two-factor
    authentication.

    When an admin stops being one, each approved application of this
    Organizer that they registered is suspended, until a moderator lifts
    it.
    The invites that person sent stop working, and they cannot
    accept an invite to this Organizer that was open at the removal. A new
    invite works.

    A two-factor step older than a few minutes gets 403
    `reauthentication_required`: confirm your two-factor method again
    (`auth/2fa/reauthenticate` with a code, or
    `auth/webauthn/reauthenticate` with a passkey), then retry.
    """
    account = _mfa_admin(request)
    require_step_up(request)
    organizer_id = _organizer_id(code)
    try:
        self_service.remove_member(organizer_id, player, actor=account)
    except self_service.NotFound:
        raise Http404 from None
    except self_service.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    return Status(204, None)


@organizer_router.post(
    "/organizers/{code}/verification-request",
    response={
        201: OrganizerVerificationRequestOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
        429: ErrorResponse,
    },
    operation_id="request_organizer_verification",
    openapi_extra=conflict_responses(
        ConflictCode.ALREADY_VERIFIED, ConflictCode.REQUEST_OPEN
    ),
)
def request_organizer_verification(
    request: HttpRequest, code: OrganizerCode, payload: OrganizerVerificationRequestIn
) -> Status[OrganizerVerificationRequestOut]:
    """Ask OPEN moderators to verify the Organizer. For an admin member
    with MFA.

    The structured form (#372) is shown to moderators, to the
    Organizer's admins while the request is open
    (`get_organizer_verification_request`), and to the submitting admin
    in their own data export; nothing of it is repeated in this answer.
    It needs at least one public event listing
    and both attestations. A named Club that does not exist gets 422
    on ``clubs``. A moderator decides; nothing is verified automatically.
    To be verified, the Organizer needs a grant from at least one Club it
    names. 409 when the Organizer is already verified or already has an
    open request. Limited to a few requests a day per Organizer, shared by
    its admins, and to a larger number a day per Account over all its
    Organizers, closed ones included; past either the answer is 429 with a
    Retry-After header.

    A two-factor step older than a few minutes gets 403
    `reauthentication_required`: confirm your two-factor method again
    (`auth/2fa/reauthenticate` with a code, or
    `auth/webauthn/reauthenticate` with a passkey), then retry.
    """
    account = _mfa_admin(request)
    require_step_up(request)
    # Another input's 422 comes before the Organizer lookup (CLAUDE.md, API).
    if shown_clubs().filter(public_code__in=payload.clubs).count() != len(
        payload.clubs
    ):
        _unknown_club()
    organizer_id = _organizer_id(code)
    try:
        self_service.check_can_request(organizer_id, actor=account)
    except self_service.NotFound:
        raise Http404 from None
    except self_service.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    # Counted only now, so a request refused above spends nothing. One that
    # loses a race after this (a request sent at the same moment, a Club
    # deleted since) has counted.
    _count(
        request,
        OrganizerVerificationRequestThrottle(organizer_id),
        AccountVerificationRequestThrottle(),
    )
    form = self_service.VerificationRequestForm(
        website=payload.website or "",
        event_links=tuple(payload.event_links),
        events_per_month=payload.events_per_month,
        matches_per_month=payload.matches_per_month,
        submission_method=payload.submission_method,
        platform_name=payload.platform_name,
        club_codes=tuple(payload.clubs),
        note=payload.note,
        attests_honest_results=payload.attests_honest_results,
        attests_void_and_unverify=payload.attests_void_and_unverify,
    )
    try:
        made = self_service.request_verification(organizer_id, actor=account, form=form)
    except self_service.UnknownClub:
        # Deleted after the check above.
        _unknown_club()
    except self_service.InvalidRequestForm:
        # The schema refuses these first; a 422, never a 500, if they drift.
        raise NinjaValidationError(
            [
                {
                    "loc": ("body",),
                    "type": "invalid",
                    "msg": self_service.FORM_INVALID_MESSAGE,
                }
            ]
        ) from None
    except self_service.NotFound:
        raise Http404 from None
    except self_service.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    return Status(
        201,
        OrganizerVerificationRequestOut(organizer=code, created_at=made.created_at),
    )


def _count(request: HttpRequest, *throttles: FixedWindowThrottle) -> None:
    """Count ``request`` in each throttle in order, and raise the 429 at
    the first that refuses it: a later one is then not counted."""
    for throttle in throttles:
        if not throttle.allow_request(request):
            wait = throttle.wait()
            raise Throttled(wait=None if wait is None else math.ceil(wait))


class OrganizerVerificationRequestThrottle(FixedWindowThrottle):
    """New verification requests per Organizer per day (#687), from
    ``API_ORGANIZER_VERIFICATION_REQUEST_THROTTLE_PER_DAY``.

    Not an operation throttle, for the same reasons as
    ``OrganizerVerificationCheckThrottle``:
    ``request_organizer_verification`` keeps the router's Account throttle
    and counts this one itself, after ``check_can_request``. An admin can
    withdraw a request and send another, so this bounds how often
    moderators get a new one. ``AccountVerificationRequestThrottle`` is
    counted right after it.
    """

    def __init__(self, organizer_id: int) -> None:
        super().__init__("organizer_verification_request")
        self._organizer_id = organizer_id

    def bucket(self, request: HttpRequest) -> str | None:
        return str(self._organizer_id)

    def limits(self) -> Windows:
        return (
            (
                "day",
                settings.API_ORGANIZER_VERIFICATION_REQUEST_THROTTLE_PER_DAY,
                DAY,
            ),
        )


class AccountVerificationRequestThrottle(FixedWindowThrottle):
    """New verification requests per Account per day, over every Organizer
    it asks for (#889).

    A close frees a place under ``ORGANIZER_CREATE_LIMIT_PER_ACCOUNT``, so
    without this an Account that creates, asks, and closes in a loop gets
    a new per-Organizer budget each time. The limit is the per-Organizer
    one times that create limit. Its own scope: an Account's row id can
    equal an Organizer's.
    """

    def __init__(self) -> None:
        super().__init__("account_verification_request")

    def bucket(self, request: HttpRequest) -> str | None:
        return account_bucket(request)

    def limits(self) -> Windows:
        return (
            (
                "day",
                settings.API_ORGANIZER_VERIFICATION_REQUEST_THROTTLE_PER_DAY
                * settings.ORGANIZER_CREATE_LIMIT_PER_ACCOUNT,
                DAY,
            ),
        )


class OrganizerVerificationCheckThrottle(FixedWindowThrottle):
    """Evidence check runs per Organizer per hour (#373), from
    ``API_ORGANIZER_VERIFICATION_CHECK_THROTTLE_PER_HOUR``.

    Not an operation throttle: ``check_organizer_verification_request``
    keeps the router's Account throttle and counts this one itself, after
    the admin check, so a caller who is not an admin of the Organizer
    never spends its budget. One instance per request, so the Organizer
    kept on it is never shared. Counted by the Organizer's row id, which
    never leaves the cache key. The rate is read on each request.
    ``AccountVerificationCheckThrottle`` is counted right after it.
    """

    def __init__(self, organizer_id: int) -> None:
        super().__init__("organizer_verification_check")
        self._organizer_id = organizer_id

    def bucket(self, request: HttpRequest) -> str | None:
        return str(self._organizer_id)

    def limits(self) -> Windows:
        return (
            (
                "hour",
                settings.API_ORGANIZER_VERIFICATION_CHECK_THROTTLE_PER_HOUR,
                HOUR,
            ),
        )


class AccountVerificationCheckThrottle(FixedWindowThrottle):
    """Evidence check runs per Account per hour, over every Organizer it
    asks for (#889): the per-Organizer limit times
    ``ORGANIZER_CREATE_LIMIT_PER_ACCOUNT``, for the same reasons as
    ``AccountVerificationRequestThrottle``."""

    def __init__(self) -> None:
        super().__init__("account_verification_check")

    def bucket(self, request: HttpRequest) -> str | None:
        return account_bucket(request)

    def limits(self) -> Windows:
        return (
            (
                "hour",
                settings.API_ORGANIZER_VERIFICATION_CHECK_THROTTLE_PER_HOUR
                * settings.ORGANIZER_CREATE_LIMIT_PER_ACCOUNT,
                HOUR,
            ),
        )


def _question_out(
    verification: OrganizerVerificationRequest,
) -> OrganizerVerificationQuestionOut | None:
    """The request's open Moderator Question (#394), or None."""
    question = verification.questions.filter(answered_at__isnull=True).first()
    if question is None:
        return None
    return OrganizerVerificationQuestionOut(
        note=question.note, asked_at=question.asked_at, answer_by=answer_by(question)
    )


def _strings(value: object) -> list[str]:
    """A stored JSON list of strings, or an empty list for anything else."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _form_out(
    verification: OrganizerVerificationRequest,
) -> OrganizerVerificationFormOut:
    """The open request's form as stored now (#470). Only the form's own
    fields: never ``statement``, ``listing_results``,
    ``accepted_evidence_level``, the requesting Account, or a row id."""
    method = verification.submission_method
    stored = _strings(verification.club_codes)
    # Only Clubs that exist and are shown (#888) now, in the stored order, so the form
    # sent back unchanged passes the unknown Club check (#470). The stored
    # codes stay for moderators.
    existing = set(
        shown_clubs()
        .filter(public_code__in=stored)
        .values_list("public_code", flat=True)
    )
    return OrganizerVerificationFormOut(
        website=verification.website,
        event_links=_strings(verification.event_links),
        events_per_month=verification.events_per_month,
        matches_per_month=verification.matches_per_month,
        # A value outside the choices (only a raw write could store one)
        # reads as null, not a 500.
        submission_method=(
            SubmissionMethod(method) if method in SubmissionMethod.values else None
        ),
        platform_name=verification.platform_name,
        clubs=[code for code in stored if code in existing],
        note=verification.note,
        attests_honest_results=verification.attests_honest_results,
        attests_void_and_unverify=verification.attests_void_and_unverify,
    )


def _checks_out(
    code: str, verification: OrganizerVerificationRequest
) -> OrganizerVerificationChecksOut:
    """The answer for the Organizer's admins with MFA. Built only after
    ``_mfa_admin`` and the admin check (``_open_request`` or
    ``update_verification_request``), so the form reaches no one else."""
    return OrganizerVerificationChecksOut(
        organizer=code,
        created_at=verification.created_at,
        form=_form_out(verification),
        has_website=bool(verification.website),
        # A pure parse of the stored URL: no lookup, no send, no log.
        website_host=stored_website_host(verification.website),
        domain_token=verification.domain_token,
        dns_record_name=DNS_RECORD_NAME,
        well_known_path=WELL_KNOWN_PATH,
        expected_value=expected_value(verification.domain_token),
        domain_check=CheckState(verification.domain_check),
        domain_checked_at=verification.domain_checked_at,
        listing_check=CheckState(verification.listing_check),
        listings_checked_at=verification.listings_checked_at,
        question=_question_out(verification),
    )


def _open_request(account: "_User", code: str) -> OrganizerVerificationRequest:
    organizer_id = _organizer_id(code)
    try:
        return self_service.open_verification_request(organizer_id, actor=account)
    except self_service.NotFound:
        raise Http404 from None


@organizer_router.get(
    "/organizers/{code}/verification-request",
    response={
        200: OrganizerVerificationChecksOut,
        403: ErrorResponse,
        404: ErrorResponse,
    },
    operation_id="get_organizer_verification_request",
)
def get_organizer_verification_request(
    request: HttpRequest, code: OrganizerCode
) -> OrganizerVerificationChecksOut:
    """The open verification request's form, domain token, and automated
    check states. For an admin member with MFA.

    `form` is the form as it stands now, with the field names
    `update_organizer_verification_request` takes, so it can be sent back
    with changes. `has_website` says whether it names a website; without
    one the domain check never runs. `website_host` is the stored
    website's host (lowercased, without a trailing dot), null without a
    website, for a scheme other than https, or for an IP address. It is
    not a promise that the domain check accepts the host.

    To show OPEN moderators that the Organizer controls its website's
    domain, publish `expected_value` as a DNS TXT record named
    `dns_record_name` in front of the website's host, or as a line of the
    file at `well_known_path` on that host, then ask for the checks again
    with `check_organizer_verification_request`. A passed domain check
    lets a moderator accept strong evidence; nothing is verified
    automatically. 404 when no request is open.
    """
    account = _mfa_admin(request)
    return _checks_out(code, _open_request(account, code))


@organizer_router.post(
    "/organizers/{code}/verification-request/checks",
    response={
        202: OrganizerVerificationChecksOut,
        403: ErrorResponse,
        404: ErrorResponse,
    },
    operation_id="check_organizer_verification_request",
)
def check_organizer_verification_request(
    request: HttpRequest, code: OrganizerCode
) -> Status[OrganizerVerificationChecksOut]:
    """Run the automated checks on the open verification request again.
    For an admin member with MFA.

    The checks run in the background: read the results later with
    `get_organizer_verification_request`. They only inform OPEN
    moderators and never verify, refuse, or close the request. Limited to
    a few runs an hour per Organizer, shared by its admins, and to a
    larger number an hour per Account over all its Organizers, closed ones
    included; past either the answer is 429 with a Retry-After header. 404
    when no request is open.
    """
    account = _mfa_admin(request)
    verification = _open_request(account, code)
    # Counted only now, after the admin check.
    _count(
        request,
        OrganizerVerificationCheckThrottle(verification.organizer_id),
        AccountVerificationCheckThrottle(),
    )
    transaction.on_commit(partial(queue_checks, verification.pk))
    return Status(202, _checks_out(code, verification))


@organizer_router.patch(
    "/organizers/{code}/verification-request",
    response={
        200: OrganizerVerificationChecksOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
        422: ErrorResponse,
        429: ErrorResponse,
    },
    operation_id="update_organizer_verification_request",
    openapi_extra=conflict_responses(
        ConflictCode.ALREADY_VERIFIED, ConflictCode.NO_OPEN_QUESTION
    ),
)
def update_organizer_verification_request(
    request: HttpRequest, code: OrganizerCode, payload: OrganizerVerificationRequestIn
) -> OrganizerVerificationChecksOut:
    """Answer a moderator's question by updating the open verification
    request. For an admin member with MFA.

    Send the whole form again, as for `request_organizer_verification`,
    with your changes. Allowed only while a moderator's question is open
    (409 otherwise); any accepted update answers it. Changing the website
    or the event listings resets the automated check states, and the
    checks run again in the background. Limited per Organizer and per
    Account, each together with `check_organizer_verification_request`;
    past either the answer is 429 with a Retry-After header. A named Club that does not exist gets
    422 on ``clubs``. Nothing is verified automatically. 404 when no
    request is open.

    A two-factor step older than a few minutes gets 403
    `reauthentication_required`: confirm your two-factor method again,
    then retry.
    """
    account = _mfa_admin(request)
    require_step_up(request)
    # Another input's 422 comes before the Organizer lookup (CLAUDE.md, API).
    if shown_clubs().filter(public_code__in=payload.clubs).count() != len(
        payload.clubs
    ):
        _unknown_club()
    verification = _open_request(account, code)
    # Counted only now, after the admin check, so a refused caller spends
    # nothing; shared with the checks operation.
    _count(
        request,
        OrganizerVerificationCheckThrottle(verification.organizer_id),
        AccountVerificationCheckThrottle(),
    )
    form = self_service.VerificationRequestForm(
        website=payload.website or "",
        event_links=tuple(payload.event_links),
        events_per_month=payload.events_per_month,
        matches_per_month=payload.matches_per_month,
        submission_method=payload.submission_method,
        platform_name=payload.platform_name,
        club_codes=tuple(payload.clubs),
        note=payload.note,
        attests_honest_results=payload.attests_honest_results,
        attests_void_and_unverify=payload.attests_void_and_unverify,
    )
    try:
        updated = self_service.update_verification_request(
            verification.organizer_id, actor=account, form=form
        )
    except self_service.UnknownClub:
        # Deleted after the check above.
        _unknown_club()
    except self_service.InvalidRequestForm:
        raise NinjaValidationError(
            [
                {
                    "loc": ("body",),
                    "type": "invalid",
                    "msg": self_service.FORM_INVALID_MESSAGE,
                }
            ]
        ) from None
    except self_service.NotFound:
        raise Http404 from None
    except self_service.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    return _checks_out(code, updated)


@organizer_router.delete(
    "/organizers/{code}/verification-request",
    response={204: None, 403: ErrorResponse, 404: ErrorResponse},
    operation_id="withdraw_organizer_verification_request",
)
def withdraw_organizer_verification_request(
    request: HttpRequest, code: OrganizerCode
) -> Status[None]:
    """Withdraw the open verification request. For any admin member with
    MFA, not only the one who sent it.

    The request is closed and kept; moderators no longer act on it, and a
    question they asked needs no answer. Nothing about the Organizer's
    verification changes. A new request can then be sent with
    `request_organizer_verification`, within its daily limit; it has a new
    `expected_value` to publish for the domain check. 404 when no request
    is open.

    A two-factor step older than a few minutes gets 403
    `reauthentication_required`: confirm your two-factor method again
    (`auth/2fa/reauthenticate` with a code, or
    `auth/webauthn/reauthenticate` with a passkey), then retry.
    """
    account = _mfa_admin(request)
    require_step_up(request)
    organizer_id = _organizer_id(code)
    try:
        self_service.withdraw_verification_request(organizer_id, actor=account)
    except self_service.NotFound:
        raise Http404 from None
    return Status(204, None)


@organizer_router.post(
    "/organizers/{code}/close",
    response={204: None, 403: ErrorResponse, 404: ErrorResponse, 409: ErrorResponse},
    operation_id="close_organizer",
    openapi_extra=conflict_responses(
        ConflictCode.ALREADY_VERIFIED,
        ConflictCode.REQUEST_OPEN,
        ConflictCode.ORGANIZER_HAS_EVENTS,
        ConflictCode.ORGANIZER_OWNS_APPLICATION,
    ),
)
def close_organizer(request: HttpRequest, code: OrganizerCode) -> Status[None]:
    """Close an Organizer that is not in use, for good. For any admin
    member with MFA.

    It must not be verified, have an open verification request (withdraw
    it first), have an Event, or own a partner application. Its name and
    the text of its past verification requests are erased, and every
    member, invite, and grant is removed, so it leaves
    `list_my_organizers` for every member and no longer counts toward the
    number an Account may create. Its other admins are told by email.
    Nobody can open it again: create a new Organizer instead.

    A two-factor step older than a few minutes gets 403
    `reauthentication_required`: confirm your two-factor method again
    (`auth/2fa/reauthenticate` with a code, or
    `auth/webauthn/reauthenticate` with a passkey), then retry.
    """
    account = _mfa_admin(request)
    require_step_up(request)
    organizer_id = _organizer_id(code)
    try:
        self_service.close_organizer(organizer_id, actor=account)
    except self_service.NotFound:
        raise Http404 from None
    except self_service.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    return Status(204, None)


def _unknown_club() -> NoReturn:
    """The 422 for a named Club that does not exist: fixed text on
    ``body.clubs``, never the code."""
    raise NinjaValidationError(
        [
            {
                "loc": ("body", "clubs"),
                "type": "invalid",
                "msg": self_service.UNKNOWN_CLUB_MESSAGE,
            }
        ]
    )


@organizer_router.get(
    "/organizers/{code}/club-grants",
    response={200: list[OrganizerClubGrantOut], 403: ErrorResponse, 404: ErrorResponse},
    operation_id="list_organizer_club_grants",
)
def list_organizer_club_grants(
    request: HttpRequest, code: OrganizerCode
) -> list[OrganizerClubGrantOut]:
    """The Clubs that allow the Organizer to name them on its Events and
    matches. For a member with MFA, admin or match manager.

    Each with its OPEN Code, name, city, region, and when it allowed the
    Organizer, ordered by Club code. A Club that is not available now, because
    an OPEN moderator took its page down, is left out until its page is back;
    its grant is kept. A Club decides this; the Organizer
    cannot add or remove one. Without MFA the answer is 403. Anyone else, a
    member on a New Member Hold included, gets the same 404 as an unknown
    code.
    """
    account = _mfa_admin(request)
    organizer_id = _organizer_id(code)
    try:
        grants = self_service.list_club_grants(organizer_id, actor=account)
    except self_service.NotFound:
        raise Http404 from None
    return [
        OrganizerClubGrantOut(
            club=grant.club,
            name=grant.name,
            city=grant.city,
            region=grant.region,
            created_at=grant.created_at,
        )
        for grant in grants
    ]
