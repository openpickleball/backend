"""Organizer self-service (#229, ADR 0054).

An Account sets up its own Organizer, invites members, and asks to be
verified. None of this gives submission authority: only
``apps.clubs.services.verify_organizer`` does (ADR 0021), so an
Organizer made here stays unverified until a moderator verifies it.

- ``create_organizer``: an active Account whose login address is
  verified creates an unverified Organizer and becomes its only member,
  as admin. Past ``ORGANIZER_CREATE_LIMIT_PER_ACCOUNT`` admin
  memberships it is refused.
- Every other function but ``accept_invite`` and ``list_club_grants``
  acts for an admin member: an active Account with
  MFA (ADR 0043) whose membership of that Organizer is admin, read from
  the database. Anyone else gets ``NotFound``, the same as an unknown
  Organizer, so the answer never says who is a member.
- ``rename_organizer``, ``invite_member``, ``list_invites``,
  ``cancel_invite`` (ADR 0186), ``list_members``,
  ``change_member_role``, ``remove_member``, ``request_verification``,
  ``check_can_request`` (whether a request could be made, without locks,
  #687),
  ``update_verification_request`` (to answer a Moderator Question, #394),
  ``withdraw_verification_request`` (to close the open request, #687),
  ``open_verification_request`` (to read the open request's form, domain
  token, and check states, #373, #470), ``set_listing`` (the public
  listing on openpb.org, #539), and ``close_organizer`` (to close an
  Organizer that is not in use, for good, #889).
  Turning the listing on also needs a verified Organizer and an admin
  aged 18 or older; any admin member turns it off.
- ``list_club_grants`` (the Clubs that granted it, #230) is for a member,
  either role, with MFA and no New Member Hold in force, verified or not
  (``apps.matches.permissions.is_organizer_member``, #776). A match
  manager needs it to name a Club on an Event. Anyone else gets the same
  ``NotFound``.
- ``accept_invite``: the invited Account, signed in with the invited
  login address, verified, and with a Player, joins with the invited
  role, while the invite's sender still has admin authority there
  (active, admin, with MFA, no New Member Hold). Joining a verified
  Organizer starts a New Member Hold of
  ``ORGANIZER_NEW_MEMBER_HOLD_HOURS`` (#232, ADR 0057): until it ends the
  member has no Organizer or admin authority. An Account removed from the
  Organizer cannot accept an invite that was open then (ADR 0186).
  Demoting or removing an admin deletes the invites it
  sent there in the same transaction. Every refusal is ``NotFound``.

On these paths an open Organizer always keeps one active admin with MFA
(``Conflict`` otherwise, #232), and removing TOTP refuses to leave one
without (``apps.accounts.mfa_views``). A close (#889) removes every
member, for good. Account deletion and the staff admin can still leave an
open Organizer without an admin; staff repair that one, never a closed
one. A verified Organizer is not
renamed here (``Conflict``). Once an Organizer is verified, an admin's
invite gives the new member trusted-submitter authority (ADR 0021) once
its New Member Hold ends and while the member has MFA, with no moderator
review of that member; a moderator may end the hold early
(``apps.clubs.services.end_member_holds``).
Each change records its Audit Events in its own transaction: never the
Organizer's name, an address, or a statement (ADR 0009).

``request_verification`` takes the structured form (#372, ADR 0064,
``VerificationRequestForm``) and checks its event links and attestations
again, so a caller other than the API cannot skip them.

Re-reviews (#394): an admin added to a verified Organizer here (an
accepted admin invite, or a promotion to admin) opens a re-review under
the Organizer lock (``apps.clubs.rereviews.open_rereview``). It changes
no authority.

Lock order: the acting Account (``FOR KEY SHARE`` through
``hold_active_account``, ``FOR NO KEY UPDATE`` in ``create_organizer``),
then, in ``request_verification``, the named Club rows (``FOR KEY
SHARE``, in id order, so none is deleted before the request names it,
and before the Organizer, as a Club grant takes the Club before the
Organizer), then the Organizer row (``FOR UPDATE``), then invite and
membership rows, as Account deletion takes the Account, then the Organizers, then
their rows (ADR 0048), and ``verify_organizer`` takes the Organizer
before its requests. ``update_verification_request`` (#394) takes the
same order as ``request_verification``, then the open request row, then
its open question row, each ``FOR UPDATE``. ``withdraw_verification_request``
(#687) takes the Account, the Organizer, then the open request row.
``close_organizer`` (#889) takes the Account, the Organizer, then its
invites, Club grants, application grants, and members, the last three in
id order, and never a Club, an Event, or a Partner Application. So no path
may wait for an Organizer while it holds one of those rows
(``apps.clubs.models.refuse_closed_organizer``). A
Re-review row is inserted only under the Organizer lock
(``accept_invite``, ``change_member_role``). Two concurrent demotions both wait on the
Organizer lock, so the last admin count cannot pass twice.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Final

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import F
from django.utils import timezone

from apps.accounts.addresses import has_verified_login_address
from apps.accounts.locks import hold_active_account
from apps.accounts.mfa import accounts_with_mfa
from apps.audit.access import delete_access_row, save_access_row
from apps.audit.models import AuditAction
from apps.audit.services import record_event, snapshot
from apps.clubs.emails import ORGANIZER_INVITE, render_organizer_invite
from apps.clubs.invites import (
    InviteModel,
    find_open_invite,
    hash_invite_key,
    invite_by_handle,
    invite_handle,
    invite_matches_account,
    lock_invites,
    new_invite_key,
    normalized_invite_email,
    refuses_account,
)
from apps.clubs.models import (
    ADMIN_ACCOUNT_MESSAGE,
    REMOVED_ORGANIZER_NAME,
    CheckState,
    Club,
    ClubOrganizerGrant,
    MemberRole,
    Organizer,
    OrganizerInvite,
    OrganizerMember,
    OrganizerVerificationQuestion,
    OrganizerVerificationRequest,
    RereviewTrigger,
    SubmissionMethod,
    admin_account_refused,
    not_held,
)
from apps.clubs.notices import (
    ORGANIZER,
    NoticeKind,
    SecurityNotice,
    account_ids,
    schedule_notice,
)
from apps.clubs.rereviews import open_rereview
from apps.clubs.verification_checks import queue_checks
from apps.clubs.verification_requests import (
    CLUBS_MAX,
    EVENT_LINKS_MAX,
    EVENTS_PER_MONTH_MAX,
    MATCHES_PER_MONTH_MAX,
    NOTE_ALLOWED,
    NOTE_MAX_LENGTH,
    PLATFORM_NAME_MAX_LENGTH,
    RULE_WITHDRAWN,
    blank_free_text,
    close_locked_request,
    free_text_ok,
    https_link,
    new_domain_token,
)
from apps.clubs.visibility import shown_club_q, shown_clubs
from apps.emails.services import queue_email
from apps.matches.permissions import is_organizer_member
from apps.players.age import is_adult
from apps.players.models import Player
from config.conflicts import ConflictCode

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

# Fixed texts, never a submitted value.
ADDRESS_NOT_VERIFIED_MESSAGE: Final = (
    "Verify your email address before creating an organizer."
)
CREATE_LIMIT_MESSAGE: Final = (
    "This account is already an admin of as many organizers as it may create."
)
OPEN_INVITES_MESSAGE: Final = (
    "This organizer has too many open invites. Cancel one, or wait until some are "
    "accepted or expire."
)
LAST_ADMIN_MESSAGE: Final = (
    "An organizer must keep at least one admin with two-factor authentication."
)
ALREADY_MEMBER_MESSAGE: Final = "You are already a member of this organizer."
ALREADY_VERIFIED_MESSAGE: Final = "This organizer is already verified."
VERIFIED_RENAME_MESSAGE: Final = (
    "A verified organizer cannot be renamed here. Ask a moderator to unverify it first."
)
REQUEST_OPEN_MESSAGE: Final = "This organizer already has an open verification request."
HAS_EVENTS_MESSAGE: Final = "An organizer that has an event cannot be closed."
OWNS_APPLICATION_MESSAGE: Final = (
    "An organizer that owns a partner application cannot be closed. Ask a "
    "moderator to move the application first."
)
NO_QUESTION_MESSAGE: Final = (
    "The verification request can be updated only to answer a moderator's question."
)
ADMIN_ACCOUNT_CONFLICT_MESSAGE: Final = ADMIN_ACCOUNT_MESSAGE
# The structured verification request (#372). Fixed text, never a value.
FORM_LINKS_MESSAGE: Final = "Give 1 to 5 https event listing links."
FORM_ATTESTATIONS_MESSAGE: Final = "Give every attestation."
FORM_INVALID_MESSAGE: Final = "The verification request form is not valid."
UNKNOWN_CLUB_MESSAGE: Final = "Choose an existing club."
# The reason a withdrawal's Audit Event holds (#687).
WITHDRAWN_REASON: Final = "An admin of the organizer withdrew the request."
# The public listing (#539, ADR 0124).
LISTING_UNVERIFIED_MESSAGE: Final = (
    "Only a verified organizer can be listed on openpb.org."
)
LISTING_AGE_MESSAGE: Final = (
    "Only an admin aged 18 or older can list the organizer on openpb.org."
)


class NotFound(LookupError):
    """The Organizer, Club, invite, member, Club admin, or grant is unknown,
    or the actor may not act on it. One answer for every cause: the API's
    404. Club self-service (``apps.clubs.club_self_service``) raises it
    too."""


class Conflict(ValueError):
    """The change would break a rule (the API's 409). Fixed text, and a
    stable ``code`` (ADR 0102)."""

    def __init__(self, code: ConflictCode, message: str) -> None:
        super().__init__(message)
        self.code = code


class InvalidRequestForm(ValueError):
    """The verification request form breaks a rule (#372). Fixed text."""


class UnknownClub(ValueError):
    """A Club the verification request names does not exist (the API's 422
    on ``clubs``). Fixed text, never the code."""

    def __init__(self) -> None:
        super().__init__(UNKNOWN_CLUB_MESSAGE)


@dataclass(frozen=True)
class VerificationRequestForm:
    """The structured verification request (#372, ADR 0064).

    ``club_codes`` are canonical Club OPEN Codes. The caller (the API
    schema) trims the text; ``request_verification`` refuses text that is
    not trimmed, and checks the event links, the attestations, the note
    and platform name (length and characters), and the other limits
    again, by the schema's own rules.
    """

    event_links: tuple[str, ...]
    events_per_month: int
    matches_per_month: int
    submission_method: str
    attests_honest_results: bool
    attests_void_and_unverify: bool
    website: str = ""
    platform_name: str = ""
    club_codes: tuple[str, ...] = ()
    note: str = ""


class AddressNotVerified(PermissionError):
    """The Account's login address is not verified (the API's 403).

    ``message`` is fixed text; the Club create passes its own (#230).
    """

    def __init__(self, message: str = ADDRESS_NOT_VERIFIED_MESSAGE) -> None:
        super().__init__(message)


@dataclass(frozen=True)
class MemberView:
    """One member as an admin sees it: never an email or a row id."""

    player: str | None
    display_name: str | None
    role: MemberRole
    you: bool


@dataclass(frozen=True)
class InviteView:
    """One open invite to an Organizer or a Club as an admin sees it (ADR
    0186): never the invited address or a row id. A Club's all give the
    admin role."""

    invite: str
    role: MemberRole
    invited_by: str | None
    invited_by_name: str | None
    you: bool
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class OrganizerClubGrantView:
    """A Club that granted the Organizer a Club Organizer Grant (#230), as
    the Organizer's members see it: the Club's public profile and when it
    granted. Never a row id."""

    club: str
    name: str
    city: str
    region: str
    created_at: datetime


def create_organizer(*, actor: "_User", name: str) -> Organizer:
    """Create an unverified Organizer with ``actor`` as its only admin.

    Raises ``AddressNotVerified`` before any write, ``Conflict`` at the
    per-Account limit, ``NotFound`` for an Account deleted meanwhile, and
    Django's ``ValidationError`` for a name the model refuses.
    """
    if not has_verified_login_address(actor):
        raise AddressNotVerified
    with transaction.atomic():
        # FOR NO KEY UPDATE: two creates by one Account run in turn, so the
        # limit holds; Account deletion's FOR UPDATE waits or is waited on.
        locked = (
            get_user_model()
            .objects.select_for_update(no_key=True)
            .filter(pk=actor.pk, is_active=True)
            .first()
        )
        if locked is None:
            raise NotFound
        admin_count = OrganizerMember.objects.filter(
            account_id=locked.pk, role=MemberRole.ADMIN
        ).count()
        if admin_count >= settings.ORGANIZER_CREATE_LIMIT_PER_ACCOUNT:
            raise Conflict(ConflictCode.CREATE_LIMIT, CREATE_LIMIT_MESSAGE)
        organizer = Organizer(name=name)
        organizer.full_clean(exclude=["public_code"])
        organizer.save()
        # No values: the name may be a person's (ADR 0009).
        record_event(
            action=AuditAction.ORGANIZER_CREATE, target=organizer, actor=locked
        )
        save_access_row(
            OrganizerMember(organizer=organizer, account=locked, role=MemberRole.ADMIN),
            actor=locked,
        )
    return organizer


def _admin_organizer(organizer_id: int, actor: "_User") -> Organizer:
    """Lock and return the Organizer when ``actor`` is its admin member.

    Call inside a transaction. Holds the Account first, then locks the
    Organizer ``FOR UPDATE``, then checks the membership, MFA, no New
    Member Hold in force, and ``is_active`` from the database
    (``_is_admin``). ``NotFound`` otherwise.
    """
    if actor.pk is None or not hold_active_account(actor.pk):
        raise NotFound
    organizer = Organizer.objects.select_for_update().filter(pk=organizer_id).first()
    if organizer is None or not _is_admin(actor.pk, organizer.pk):
        raise NotFound
    return organizer


def _is_admin(account_id: int, organizer_id: int) -> bool:
    return bool(
        OrganizerMember.objects.filter(
            # A held member has no admin authority either (#232).
            not_held(),
            organizer_id=organizer_id,
            account_id=account_id,
            role=MemberRole.ADMIN,
            account__is_active=True,
            account_id__in=accounts_with_mfa(),
        ).exists()
    )


def rename_organizer(organizer_id: int, *, actor: "_User", name: str) -> bool:
    """Change the Organizer's name; True when it changed.

    An unchanged name records nothing. A change records one
    ``organizer.change`` event naming the field, never its value.
    ``Conflict`` while the Organizer is verified, checked under its lock:
    a moderator verified it under its name, so a new name needs that
    review again (unverify first, or staff rename it in the admin).
    """
    with transaction.atomic():
        organizer = _admin_organizer(organizer_id, actor)
        if organizer.is_verified:
            raise Conflict(ConflictCode.NAME_LOCKED, VERIFIED_RENAME_MESSAGE)
        old = organizer.name
        organizer.name = name
        organizer.full_clean(exclude=["public_code"])
        if organizer.name == old:
            return False
        organizer.save(update_fields=["name"])
        record_event(
            action=AuditAction.ORGANIZER_CHANGE,
            target=organizer,
            actor=actor,
            after={"fields": ["name"]},
        )
    return True


def close_organizer(organizer_id: int, *, actor: "_User") -> None:
    """Close an Organizer that is not in use (#889, ADR 0054 as amended).
    Final: nobody reopens it.

    For an admin member (``_admin_organizer``, ``NotFound`` otherwise).
    ``Conflict``, writing nothing, when it is verified, has an open
    verification request, has an Event (a Match reaches an Organizer only
    through one, and an Event a Match names is never deleted), or owns a
    Partner Application in any state, checked in that order. A row that
    would newly name the Organizer holds it first
    (``apps.clubs.models.refuse_closed_organizer``), so one made at the
    same moment is seen here or refused there.

    Everything goes in one transaction, since Account deletion cannot find
    the Organizer once its members are gone: the invites, the Club grants,
    the application grants, and the members are deleted, the free text of
    past requests is blanked, and the name becomes the placeholder. The
    last admin rule does not apply. Records one removal per grant and
    member, and one ``organizer.close`` naming the name field, never its
    value. The other admins get one notice in place of one per removal;
    the Clubs' admins get their own.
    """
    with transaction.atomic():
        organizer = _admin_organizer(organizer_id, actor)
        _check_requestable(organizer)
        if organizer.events.exists():
            raise Conflict(ConflictCode.ORGANIZER_HAS_EVENTS, HAS_EVENTS_MESSAGE)
        if organizer.partner_applications.exists():
            raise Conflict(
                ConflictCode.ORGANIZER_OWNS_APPLICATION, OWNS_APPLICATION_MESSAGE
            )
        lock_invites(OrganizerInvite.objects.filter(organizer_id=organizer.pk))
        organizer.invites.all().delete()
        # Each kind is locked, all of it, before its first delete: staff can
        # move a grant or a member to another Organizer without this one's
        # lock, and one moved while this waits is no longer in the list.
        for club_grant in list(
            organizer.club_grants.select_for_update(of=("self",)).order_by("pk")
        ):
            delete_access_row(club_grant, actor=actor)
        for application_grant in list(
            organizer.application_grants.select_for_update(of=("self",)).order_by("pk")
        ):
            delete_access_row(application_grant, actor=actor, notify=False)
        members = list(organizer.members.select_for_update(of=("self",)).order_by("pk"))
        for member in members:
            delete_access_row(member, actor=actor, notify=False)
        blank_free_text(organizer.pk)
        organizer.name = REMOVED_ORGANIZER_NAME
        organizer.closed_at = timezone.now()
        organizer.save(update_fields=["name", "closed_at"])
        record_event(
            action=AuditAction.ORGANIZER_CLOSE,
            target=organizer,
            actor=actor,
            before={"closed_at": None},
            after={**snapshot(organizer, ["closed_at"]), "fields": ["name"]},
        )
        schedule_notice(
            SecurityNotice(
                kind=NoticeKind.ORGANIZER_CLOSED,
                scope=ORGANIZER,
                scope_id=organizer.pk,
                code=organizer.public_code,
                # No admin is left at commit, so they are named here.
                told=account_ids(
                    *(
                        member.account_id
                        for member in members
                        if member.role == MemberRole.ADMIN
                    )
                )
                - account_ids(actor),
            )
        )


def set_listing(organizer_id: int, *, actor: "_User", listed: bool) -> bool:
    """Turn the Organizer's public listing on or off; True when it changed.

    For an admin member (``_admin_organizer``, ``NotFound`` otherwise).
    Turning it on is checked every time, already on or not: the
    Organizer must be verified (``Conflict`` ``listing_unverified``), and
    the actor's Player, read from the database, must have a birth year and
    month that make them 18 or older on the age limit date (``Conflict``
    ``listing_age``; no Player, or a removed birth, is refused too). Any
    admin member turns it off. An unchanged value records nothing; a
    change records one ``organizer.change`` with the old and new value
    (#539, ADR 0124).
    """
    with transaction.atomic():
        organizer = _admin_organizer(organizer_id, actor)
        if listed:
            if not organizer.is_verified:
                raise Conflict(
                    ConflictCode.LISTING_UNVERIFIED, LISTING_UNVERIFIED_MESSAGE
                )
            if not _adult(actor):
                raise Conflict(ConflictCode.LISTING_AGE, LISTING_AGE_MESSAGE)
        old = organizer.listed
        if old == listed:
            return False
        organizer.listed = listed
        organizer.save(update_fields=["listed"])
        record_event(
            action=AuditAction.ORGANIZER_CHANGE,
            target=organizer,
            actor=actor,
            before={"listed": old},
            after={"listed": listed},
        )
    return True


def _adult(actor: "_User") -> bool:
    """Whether the actor's Player is 18 or older on the age limit date.

    The birth fields are encrypted, so they are read in Python.
    """
    player = (
        Player.objects.filter(account_id=actor.pk)
        .only("birth_year", "birth_month")
        .first()
    )
    if player is None or player.birth_year is None or player.birth_month is None:
        return False
    return is_adult(player.birth_year, player.birth_month)


def invite_member(organizer_id: int, *, actor: "_User", email: str, role: str) -> None:
    """Invite ``email`` to join the Organizer as ``role``.

    Raises ``InvalidInviteEmail`` before any lookup, ``NotFound`` for an
    actor who is not its admin, and ``Conflict`` when a new address would
    pass ``ORGANIZER_OPEN_INVITES_LIMIT`` (re-inviting an address whose
    earlier invite expired counts as new). Otherwise does the same for
    every address, whether or not it has an Account or is a member's
    (ADR 0186): replaces its earlier invite to this Organizer, stores the
    new key's hash, and records one ``organizer_invite.create`` event (the
    OPEN Code and the role). Then it queues one email with the link,
    except to an address that is a member's login.
    """
    address = normalized_invite_email(email)
    role = MemberRole(role)
    now = timezone.now()
    with transaction.atomic():
        organizer = _admin_organizer(organizer_id, actor)
        earlier = (
            OrganizerInvite.objects.select_for_update()
            .filter(organizer_id=organizer.pk, email=address)
            .first()
        )
        # Replacing a still open invite adds none; anything else adds one.
        if earlier is None or earlier.expires_at <= now:
            open_count = OrganizerInvite.objects.filter(
                organizer_id=organizer.pk, expires_at__gt=now
            ).count()
            if open_count >= settings.ORGANIZER_OPEN_INVITES_LIMIT:
                raise Conflict(ConflictCode.OPEN_INVITES_LIMIT, OPEN_INVITES_MESSAGE)
        if earlier is not None:
            earlier.delete()
        key = new_invite_key()
        invite = OrganizerInvite.objects.create(
            organizer=organizer,
            email=address,
            key_hash=hash_invite_key(key),
            role=role,
            invited_by=actor,
            expires_at=now + timedelta(days=settings.ORGANIZER_INVITE_DAYS),
        )
        record_event(
            action=AuditAction.ORGANIZER_INVITE_CREATE,
            target=invite,
            actor=actor,
            # The OPEN Code and the role, never the address (ADR 0009).
            after={"organizer": organizer.public_code, "role": str(role)},
        )
        if _member_address(organizer.pk, address):
            # A member needs no link: the key is kept nowhere, so nobody
            # can accept this invite.
            return
        queue_email(
            render_organizer_invite(
                address,
                organizer_code=organizer.public_code,
                role=role,
                key=key,
                expires_at=invite.expires_at,
            ),
            template=ORGANIZER_INVITE,
        )


def _member_address(organizer_id: int, address: str) -> bool:
    """Whether ``address`` is the login of one of the Organizer's members."""
    try:
        account = get_user_model().objects.get_by_natural_key(address)
    except get_user_model().DoesNotExist:
        return False
    return bool(
        OrganizerMember.objects.filter(
            organizer_id=organizer_id, account_id=account.pk
        ).exists()
    )


def list_invites(organizer_id: int, *, actor: "_User") -> list[InviteView]:
    """The Organizer's open invites, newest first (ADR 0186): who sent
    each, its role, and when it ends. Never the invited address."""
    with transaction.atomic():
        organizer = _admin_organizer(organizer_id, actor)
        invites = (
            OrganizerInvite.objects.filter(
                organizer_id=organizer.pk, expires_at__gt=timezone.now()
            )
            .select_related("invited_by__player")
            .order_by("-created_at", "-pk")
        )
        return [
            invite_view(invite, actor, role=MemberRole(invite.role))
            for invite in invites
        ]


def invite_view(
    invite: InviteModel, actor: "_User", *, role: MemberRole = MemberRole.ADMIN
) -> InviteView:
    """``invite`` as an admin sees it. Load it with ``invited_by__player``.
    The sender reads as a member does in ``list_members``."""
    sender = invite.invited_by
    player = getattr(sender, "player", None)
    return InviteView(
        invite=invite_handle(invite),
        role=role,
        invited_by=player.public_code if player is not None else None,
        invited_by_name=(
            player.display_name if player is not None and sender.is_active else None
        ),
        you=invite.invited_by_id == actor.pk,
        created_at=invite.created_at,
        expires_at=invite.expires_at,
    )


def cancel_invite(organizer_id: int, handle: str, *, actor: "_User") -> None:
    """End the open invite ``handle`` names, whoever sent it (ADR 0186).

    ``NotFound`` when no open invite to this Organizer has that handle.
    Records one ``organizer_invite.cancel`` event with the OPEN Code and
    the role, never the address.
    """
    with transaction.atomic():
        organizer = _admin_organizer(organizer_id, actor)
        invite = invite_by_handle(
            OrganizerInvite.objects.filter(organizer_id=organizer.pk), handle
        )
        if invite is None:
            raise NotFound
        record_event(
            action=AuditAction.ORGANIZER_INVITE_CANCEL,
            target=invite,
            actor=actor,
            before={"organizer": organizer.public_code, "role": invite.role},
        )
        invite.delete()


def accept_invite(key: str, *, actor: "_User") -> OrganizerMember:
    """Make ``actor`` a member with the invite's role; delete the invite.

    ``NotFound`` for an unknown, malformed, or expired key, another
    address, an unverified login address, an Account with no Player, and
    the verifier of a verified Organizer (``OrganizerMember.save``), an
    invite whose sender no longer has admin authority there (active,
    admin, with MFA), and an Account removed from the Organizer while the
    invite was open (ADR 0186).
    ``Conflict`` when ``actor`` is already a member; the invite is
    deleted then too.
    """
    found = find_open_invite(OrganizerInvite.objects.all(), key)
    if found is None or actor.pk is None:
        raise NotFound
    already_member = False
    with transaction.atomic():
        if not hold_active_account(actor.pk):
            raise NotFound
        organizer = (
            Organizer.objects.select_for_update().filter(pk=found.organizer_id).first()
        )
        invite = find_open_invite(
            OrganizerInvite.objects.select_for_update().filter(pk=found.pk), key
        )
        if organizer is None or invite is None:
            raise NotFound
        if not invite_matches_account(invite, actor):
            raise NotFound
        if refuses_account(invite, actor):
            raise NotFound
        if not _sender_still_admin(invite):
            # The invite gives no more authority than its sender holds now.
            raise NotFound
        if not Player.objects.filter(account_id=actor.pk).exists():
            raise NotFound
        if OrganizerMember.objects.filter(
            organizer_id=organizer.pk, account_id=actor.pk
        ).exists():
            invite.delete()
            already_member = True
        else:
            membership = OrganizerMember(
                organizer=organizer,
                account=actor,
                role=invite.role,
                hold_ends_at=_hold_ends_at(organizer),
            )
            try:
                save_access_row(membership, actor=actor)
            except ValidationError:
                # The verifier of a verified Organizer cannot join it.
                raise NotFound from None
            invite.delete()
            if membership.role == MemberRole.ADMIN and organizer.is_verified:
                # A new admin of a verified Organizer goes back to the
                # moderators (#394), under the Organizer lock.
                open_rereview(organizer, trigger=RereviewTrigger.ADMIN_ADDED)
    if already_member:
        raise Conflict(ConflictCode.ALREADY_MEMBER, ALREADY_MEMBER_MESSAGE)
    return membership


def _hold_ends_at(organizer: Organizer) -> datetime | None:
    """When a member joining ``organizer`` now gets authority (#232, ADR
    0057): ``ORGANIZER_NEW_MEMBER_HOLD_HOURS`` from now while it is
    verified (read under the Organizer lock), None when it is not or the
    hold is off."""
    hours = settings.ORGANIZER_NEW_MEMBER_HOLD_HOURS
    if not organizer.is_verified or hours <= 0:
        return None
    return timezone.now() + timedelta(hours=hours)


def _sender_still_admin(invite: OrganizerInvite) -> bool:
    """Whether the invite's sender still has admin authority there: the
    same rule as ``_is_admin`` (active, admin role, MFA, no New Member
    Hold in force). Call under the Organizer lock, which every membership
    change takes first."""
    return _is_admin(invite.invited_by_id, invite.organizer_id)


def _delete_sent_invites(organizer: Organizer, account_id: int) -> None:
    """Delete the invites ``account_id`` sent to ``organizer``. Call in the
    transaction that demotes or removes that admin, under the Organizer
    lock, so none outlives the sender's authority. Locks every invite there
    first: a removal also writes on the ones that stay (ADR 0186)."""
    lock_invites(OrganizerInvite.objects.filter(organizer_id=organizer.pk))
    OrganizerInvite.objects.filter(
        organizer_id=organizer.pk, invited_by_id=account_id
    ).delete()


def list_members(organizer_id: int, *, actor: "_User") -> list[MemberView]:
    """The Organizer's members, admins first, then by Player OPEN Code.

    Each with its Player's OPEN Code and display name (None when the
    Account has no Player, or the display name when it is inactive), its
    role, and whether it is ``actor``.
    """
    with transaction.atomic():
        organizer = _admin_organizer(organizer_id, actor)
        memberships = (
            OrganizerMember.objects.filter(organizer_id=organizer.pk)
            .select_related("account__player")
            .order_by(
                "role",
                F("account__player__public_code").asc(nulls_last=True),
                "pk",
            )
        )
        views = [_member_view(membership, actor) for membership in memberships]
    return views


def _member_view(membership: OrganizerMember, actor: "_User") -> MemberView:
    """``membership`` as an admin sees it. Load it with ``account__player``."""
    account = membership.account
    player = getattr(account, "player", None)
    return MemberView(
        player=player.public_code if player is not None else None,
        display_name=(
            player.display_name if player is not None and account.is_active else None
        ),
        role=MemberRole(membership.role),
        you=membership.account_id == actor.pk,
    )


def _target_membership(organizer: Organizer, player_code: str) -> OrganizerMember:
    membership = (
        OrganizerMember.objects.select_for_update(of=("self",))
        .filter(organizer_id=organizer.pk, account__player__public_code=player_code)
        .first()
    )
    if membership is None:
        raise NotFound
    return membership


def _keeps_an_admin(organizer: Organizer, leaving: OrganizerMember) -> bool:
    """Whether an active admin with MFA and no New Member Hold in force,
    other than ``leaving``, stays (#232). Call under the Organizer lock, so
    concurrent changes count in turn."""
    others = (
        OrganizerMember.objects.filter(
            not_held(),
            organizer_id=organizer.pk,
            role=MemberRole.ADMIN,
            account__is_active=True,
            account_id__in=accounts_with_mfa(),
        )
        .exclude(pk=leaving.pk)
        .count()
    )
    return others > 0


def change_member_role(
    organizer_id: int, player_code: str, *, actor: "_User", role: str
) -> MemberView:
    """Give the member whose Player has ``player_code`` the role ``role``.

    Returns the changed member, read in the change's transaction, so an
    admin who demoted themselves gets it too. ``NotFound`` when no member
    of this Organizer has that Player, and ``Conflict`` when it would
    leave no active admin with MFA and no New Member Hold in force, or
    would make an admin of an Account
    that is inactive or whose login address is not verified (#232). An
    unchanged role records nothing.
    """
    role = MemberRole(role)
    with transaction.atomic():
        organizer = _admin_organizer(organizer_id, actor)
        membership = _target_membership(organizer, player_code)
        if (
            membership.role == MemberRole.ADMIN
            and role != MemberRole.ADMIN
            and not _keeps_an_admin(organizer, membership)
        ):
            raise Conflict(ConflictCode.LAST_ADMIN, LAST_ADMIN_MESSAGE)
        if (
            role == MemberRole.ADMIN
            and membership.role != MemberRole.ADMIN
            and admin_account_refused(membership.account_id)
        ):
            # An admin needs an active Account with a verified address (#232).
            raise Conflict(
                ConflictCode.ADMIN_ACCOUNT_REFUSED, ADMIN_ACCOUNT_CONFLICT_MESSAGE
            )
        if membership.role == MemberRole.ADMIN and role != MemberRole.ADMIN:
            _delete_sent_invites(organizer, membership.account_id)
        promoted = role == MemberRole.ADMIN and membership.role != MemberRole.ADMIN
        membership.role = role
        save_access_row(membership, actor=actor)
        if promoted and organizer.is_verified:
            # A new admin of a verified Organizer goes back to the
            # moderators (#394), under the Organizer lock.
            open_rereview(organizer, trigger=RereviewTrigger.ADMIN_ADDED)
        changed = OrganizerMember.objects.select_related("account__player").get(
            pk=membership.pk
        )
        return _member_view(changed, actor)


def remove_member(organizer_id: int, player_code: str, *, actor: "_User") -> None:
    """Remove the member whose Player has ``player_code``.

    ``NotFound`` when no member of this Organizer has that Player, and
    ``Conflict`` when it would leave no active admin with MFA and no New
    Member Hold in force (#232).
    """
    with transaction.atomic():
        organizer = _admin_organizer(organizer_id, actor)
        membership = _target_membership(organizer, player_code)
        if membership.role == MemberRole.ADMIN and not _keeps_an_admin(
            organizer, membership
        ):
            raise Conflict(ConflictCode.LAST_ADMIN, LAST_ADMIN_MESSAGE)
        _delete_sent_invites(organizer, membership.account_id)
        delete_access_row(membership, actor=actor)


def _check_form(form: VerificationRequestForm) -> None:
    """Refuse a form that breaks the rules, with fixed text (#372)."""
    links = form.event_links
    if not 1 <= len(links) <= EVENT_LINKS_MAX or any(
        https_link(link) != link for link in links
    ):
        raise InvalidRequestForm(FORM_LINKS_MESSAGE)
    if not (
        form.attests_honest_results is True and form.attests_void_and_unverify is True
    ):
        raise InvalidRequestForm(FORM_ATTESTATIONS_MESSAGE)
    counts_ok = all(
        isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= limit
        for value, limit in (
            (form.events_per_month, EVENTS_PER_MONTH_MAX),
            (form.matches_per_month, MATCHES_PER_MONTH_MAX),
        )
    )
    platform = form.submission_method == SubmissionMethod.PLATFORM
    if (
        not counts_ok
        or form.submission_method not in SubmissionMethod.values
        or (form.website and https_link(form.website) != form.website)
        or platform != bool(form.platform_name)
        or not free_text_ok(form.platform_name, max_length=PLATFORM_NAME_MAX_LENGTH)
        or not free_text_ok(form.note, max_length=NOTE_MAX_LENGTH, allowed=NOTE_ALLOWED)
        or len(form.club_codes) > CLUBS_MAX
        or len(set(form.club_codes)) != len(form.club_codes)
    ):
        raise InvalidRequestForm(FORM_INVALID_MESSAGE)


def _hold_clubs(codes: tuple[str, ...]) -> list[int]:
    """Hold the named Club rows ``FOR KEY SHARE`` in id order, so none is
    deleted before the request names it, and return their ids.
    ``UnknownClub`` when one does not exist or is taken down (#888). Django has no share
    modes, so this is raw SQL, as in ``apps.accounts.locks``."""
    if not codes:
        return []
    table = connection.ops.quote_name(Club._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT id FROM {table} WHERE public_code = ANY(%s) "  # noqa: S608 - table name from the model, the list is a parameter
            "AND taken_down_at IS NULL ORDER BY id FOR KEY SHARE",
            [list(codes)],
        )
        ids = [int(row[0]) for row in cursor.fetchall()]
    if len(ids) != len(codes):
        raise UnknownClub
    return ids


def _check_requestable(organizer: Organizer) -> None:
    """``Conflict`` when the Organizer is already verified or has an open
    request. One rule for ``check_can_request`` and
    ``request_verification``."""
    if organizer.is_verified:
        raise Conflict(ConflictCode.ALREADY_VERIFIED, ALREADY_VERIFIED_MESSAGE)
    if OrganizerVerificationRequest.objects.filter(
        organizer_id=organizer.pk, closed_at__isnull=True
    ).exists():
        raise Conflict(ConflictCode.REQUEST_OPEN, REQUEST_OPEN_MESSAGE)


def check_can_request(organizer_id: int, *, actor: "_User") -> None:
    """Whether ``actor`` could request verification now, read without
    locks (#687): ``NotFound`` unless an admin member, then the
    ``Conflict``s of ``request_verification``, which checks both again
    under its locks. The API calls it before it counts the daily limit, so
    a request refused here spends nothing. Two sent at the same moment can
    both pass here; then both count and one gets the ``Conflict``."""
    if actor.pk is None or not _is_admin(actor.pk, organizer_id):
        raise NotFound
    organizer = Organizer.objects.filter(pk=organizer_id).first()
    if organizer is None:
        raise NotFound
    _check_requestable(organizer)


def request_verification(
    organizer_id: int, *, actor: "_User", form: VerificationRequestForm
) -> OrganizerVerificationRequest:
    """Ask moderators to verify the Organizer, on the structured ``form``
    (#372, ADR 0064).

    ``InvalidRequestForm`` for a form with no event link, a link that is
    not ``https``, a missing attestation, or another broken limit, before
    any lock. ``NotFound`` for an actor who is not an admin member,
    checked first without locks (so a non-admin holds no Club row) and
    again under the Organizer lock. ``UnknownClub`` when a named Club does
    not exist. ``Conflict``
    when it is already verified or has an open request. Records one
    ``organizer_verification_request.create`` event with the Organizer's
    OPEN Code only, and queues the automated evidence checks (#373) after
    commit. Changes nothing about verification.
    """
    _check_form(form)
    # Read without locks, so a non-admin holds no Club row; the full check
    # runs again under the Organizer lock (_admin_organizer).
    if actor.pk is None or not _is_admin(actor.pk, organizer_id):
        raise NotFound
    with transaction.atomic():
        if not hold_active_account(actor.pk):
            raise NotFound
        _hold_clubs(form.club_codes)
        organizer = _admin_organizer(organizer_id, actor)
        _check_requestable(organizer)
        request = OrganizerVerificationRequest.objects.create(
            organizer=organizer,
            website=form.website,
            event_links=list(form.event_links),
            events_per_month=form.events_per_month,
            matches_per_month=form.matches_per_month,
            submission_method=form.submission_method,
            platform_name=form.platform_name,
            note=form.note,
            attests_honest_results=True,
            attests_void_and_unverify=True,
            club_codes=list(form.club_codes),
            domain_token=new_domain_token(),
        )
        record_event(
            action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CREATE,
            target=request,
            actor=actor,
            after={"organizer": organizer.public_code},
        )
        # The automated evidence checks (#373), once the request exists.
        transaction.on_commit(partial(queue_checks, request.pk))
    return request


# The form fields whose change resets the check states (#394).
_CHECKED_FIELDS: Final = frozenset({"website", "event_links"})
# The check states the change event records when a reset changed them.
_CHECK_STATES: Final = ("domain_check", "listing_check")
_CHECK_RESET: Final[dict[str, object]] = {
    "domain_check": CheckState.NOT_RUN,
    "domain_checked_at": None,
    "listing_check": CheckState.NOT_RUN,
    "listings_checked_at": None,
    "listing_results": [],
}


def _form_values(form: VerificationRequestForm) -> dict[str, object]:
    return {
        "website": form.website,
        "event_links": list(form.event_links),
        "events_per_month": form.events_per_month,
        "matches_per_month": form.matches_per_month,
        "submission_method": form.submission_method,
        "platform_name": form.platform_name,
        "club_codes": list(form.club_codes),
        "note": form.note,
    }


def _keep_removed_clubs(stored: object, codes: list[str]) -> list[str]:
    """The Club codes to store for an update's ``codes`` (#470).

    The admins' form lists only Clubs that exist now and are not taken down
    (#888), and a Club delete or take down keeps the stored codes for
    moderators, so a stored code whose Club is
    gone, or taken down (#888), keeps its stored place. The form's codes fill the other
    places in order, and any left over follow. The form cannot name such a Club
    (``UnknownClub``), so no code appears twice. The unchanged form
    stores the same list.

    The list never holds more than ``CLUBS_MAX`` codes. The form's codes
    always stay, and removed Clubs' codes keep their places only while
    the total fits: the extra ones are dropped from the end of the stored
    order.
    """
    old = (
        [code for code in stored if isinstance(code, str)]
        if isinstance(stored, list)
        else []
    )
    existing = set(
        shown_clubs().filter(public_code__in=old).values_list("public_code", flat=True)
    )
    removed = [code for code in old if code not in existing]
    dropped = set(removed[max(CLUBS_MAX - len(codes), 0) :])
    fill = iter(codes)
    kept: list[str] = []
    for code in old:
        if code in dropped:
            continue
        if code not in existing:
            kept.append(code)
        elif (code_now := next(fill, None)) is not None:
            kept.append(code_now)
    kept.extend(fill)
    return kept


def update_verification_request(
    organizer_id: int, *, actor: "_User", form: VerificationRequestForm
) -> OrganizerVerificationRequest:
    """Answer the open request's Moderator Question by updating its form
    (#394, ADR 0064 as amended), and return the request.

    The same form and checks as ``request_verification``
    (``InvalidRequestForm``, ``UnknownClub``), and the same admin rule
    (``NotFound``, checked without locks first, then under the Organizer
    lock), with the same lock order, then the open request and its open
    question ``FOR UPDATE``. ``NotFound`` when no request is open,
    ``Conflict`` when the Organizer is verified or the request has no open
    question. Any accepted update answers the question, even one that
    changes nothing. A changed website or event links resets the check
    states (``domain_token`` stays), so a passed check never carries over
    to a new website. A stored code of a Club deleted or taken down (#888)
    since keeps its place
    (``_keep_removed_clubs``) while the list stays within ``CLUBS_MAX``,
    so the admins' form sent back unchanged changes nothing. Records one ``organizer_verification_request.change``
    with the changed field names only (and, when the reset changed them,
    ``domain_check`` and ``listing_check`` before and after), and queues
    the checks after commit.
    """
    _check_form(form)
    if actor.pk is None or not _is_admin(actor.pk, organizer_id):
        raise NotFound
    with transaction.atomic():
        if not hold_active_account(actor.pk):
            raise NotFound
        _hold_clubs(form.club_codes)
        organizer = _admin_organizer(organizer_id, actor)
        if organizer.is_verified:
            raise Conflict(ConflictCode.ALREADY_VERIFIED, ALREADY_VERIFIED_MESSAGE)
        request = (
            OrganizerVerificationRequest.objects.select_for_update()
            .filter(organizer_id=organizer.pk, closed_at__isnull=True)
            .first()
        )
        if request is None:
            raise NotFound
        question = (
            OrganizerVerificationQuestion.objects.select_for_update()
            .filter(request_id=request.pk, answered_at__isnull=True)
            .first()
        )
        if question is None:
            raise Conflict(ConflictCode.NO_OPEN_QUESTION, NO_QUESTION_MESSAGE)
        values = _form_values(form)
        values["club_codes"] = _keep_removed_clubs(
            request.club_codes, list(form.club_codes)
        )
        changed = sorted(
            name for name, value in values.items() if getattr(request, name) != value
        )
        for name in changed:
            setattr(request, name, values[name])
        written = list(changed)
        states_before = {name: getattr(request, name) for name in _CHECK_STATES}
        if _CHECKED_FIELDS.intersection(changed):
            # A passed check is about the old website or links.
            for name, value in _CHECK_RESET.items():
                setattr(request, name, value)
            written += list(_CHECK_RESET)
        if written:
            request.save(update_fields=written)
        question.answered_at = timezone.now()
        question.save(update_fields=["answered_at"])
        # Field names only, never a value (ADR 0009), plus the two check
        # states when the update reset them.
        after: dict[str, object] = {"fields": changed, "question": "answered"}
        before: dict[str, object] | None = None
        states_after = {name: getattr(request, name) for name in _CHECK_STATES}
        if states_after != states_before:
            before = {name: str(value) for name, value in states_before.items()}
            after.update({name: str(value) for name, value in states_after.items()})
        record_event(
            action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHANGE,
            target=request,
            actor=actor,
            before=before,
            after=after,
        )
        transaction.on_commit(partial(queue_checks, request.pk))
    return request


def withdraw_verification_request(organizer_id: int, *, actor: "_User") -> None:
    """Withdraw the Organizer's open verification request (#687, ADR 0064
    as amended): close it and keep the row.

    For any admin member, not only the one who sent it
    (``_admin_organizer``). ``NotFound`` for anyone else and when no
    request is open, recording nothing. A verify closes the open request
    in its own transaction, so a verified Organizer has none. Records one
    ``organizer_verification_request.close`` with rule ``withdrawn`` and a
    fixed reason. An open Moderator Question stays as it is, as with every
    other close. Changes nothing about verification.
    """
    with transaction.atomic():
        organizer = _admin_organizer(organizer_id, actor)
        # Read again after any wait for the row, so a moderator's close
        # that committed first leaves none.
        locked = (
            OrganizerVerificationRequest.objects.select_for_update()
            .filter(organizer_id=organizer.pk, closed_at__isnull=True)
            .first()
        )
        if locked is None:
            raise NotFound
        close_locked_request(
            locked, actor=actor, reason=WITHDRAWN_REASON, rule=RULE_WITHDRAWN
        )


def open_verification_request(
    organizer_id: int, *, actor: "_User"
) -> OrganizerVerificationRequest:
    """The Organizer's open verification request, for an admin member
    (``_admin_organizer``), to read its form, domain token, and check
    states (#373, #470). ``NotFound`` for anyone else and when no request
    is open."""
    with transaction.atomic():
        organizer = _admin_organizer(organizer_id, actor)
        request = OrganizerVerificationRequest.objects.filter(
            organizer_id=organizer.pk, closed_at__isnull=True
        ).first()
    if request is None:
        raise NotFound
    return request


def list_club_grants(
    organizer_id: int, *, actor: "_User"
) -> list[OrganizerClubGrantView]:
    """The Clubs that granted the Organizer a Club Organizer Grant (#230),
    by Club OPEN Code, a taken-down one left out (#888). For a member, either role
    (``is_organizer_member``, #776); ``NotFound`` for anyone else. A read that decides
    nothing, so it takes no lock."""
    if not is_organizer_member(actor, organizer_id):
        raise NotFound
    grants = (
        ClubOrganizerGrant.objects.filter(
            shown_club_q("club__"), organizer_id=organizer_id
        )
        .select_related("club")
        .order_by("club__public_code")
    )
    return [
        OrganizerClubGrantView(
            club=grant.club.public_code,
            name=grant.club.name,
            city=grant.club.city,
            region=grant.club.region,
            created_at=grant.created_at,
        )
        for grant in grants
    ]
