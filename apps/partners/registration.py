"""Self-serve Partner Application registration and the production access
request (#430, ADR 0064 as amended).

Neither gives production access: only the approval service
(``apps.partners.approval``) approves, and only while a request is open.

- ``register_application``: an active Account whose login address is
  verified (``AddressNotVerified`` otherwise, before any write) registers
  a confidential ``client_credentials`` application it owns. It starts
  unapproved, in the sandbox, with no Scope Set and no request open, and
  records the requested Scope Set, the purpose, the security contact,
  https redirect URIs (optional), and when the sharing rules were
  accepted. The raw client secret, from django-oauth-toolkit's
  ``generate_client_secret``, is returned once and stored hashed; it is
  never logged. An Account may own at most ``PARTNER_APPLICATIONS_PER_ACCOUNT``
  applications that are not revoked (``Conflict``). An optional owning
  Organizer, named by OPEN Code, must be one the Account is an admin
  member of (with MFA, no New Member Hold, ``apps.clubs.self_service._is_admin``):
  an unknown or malformed code and one it may not manage get the same
  ``InvalidOrganizer`` text; one that is not verified gets its own.
  Without one, the application is a platform. A registration that names
  an Organizer gets ADR 0057's protections (#430): the API asks for a
  recent second factor step first (``require_step_up``), and the service
  records one ``oauth_app.register`` Audit Event and, after commit, a
  security notice to the Organizer's other active admins. A platform's
  registration records neither: it acts for no Organizer until one grants
  it.
- ``request_production_access``: the owner, with MFA (``MFANeeded``),
  opens a request (``production_requested_at``) and records one
  ``oauth_app.request`` Audit Event with the requested Scope Set and the
  request time before and after (and, for a raise, the pending first
  approval). It may raise the requested Scope Set to one that holds
  every scope of it (read only or results only to submitter), or fill an
  empty one, never narrow it or move between read only and results only,
  which do not hold each other (``InvalidScopeSet``, #678).
  A raise goes back to review: it clears a pending first approval
  (``apps.partners.approval.clear_pending_first_approval``). A revoked or
  suspended application, one whose owner is no longer an admin member of
  its owning Organizer (checked again under the Organizer's lock, #430),
  and an approved one that already holds the requested set, get
  ``Conflict``. An AI assistant (#942) asks with no Scope Set: naming one
  is ``InvalidScopeSet``, and an approved one has nothing more to ask for
  (``Conflict``). A request already open with no change
  returns False and records nothing. Another Account's application and an unknown ``client_id``
  get ``NotFound``. The owner cannot edit registration data after
  registration: there is no operation for it, but for the card origins
  below.
- ``set_card_origins`` (#717, ADR 0149): the owner, with MFA, replaces the
  list of sites that may frame the application's rating cards. It needs no
  review: it only narrows where OPEN's own cards of the application may
  show. ``card_origin`` is the one rule for an origin, shared by the API
  schema, both services, and the card's ``frame-ancestors``. A change
  records one ``oauth_app.card_origins`` Audit Event with the number of
  origins before and after, never an origin; the same list again writes
  nothing. A revoked application gets ``Conflict``, and so does one whose
  owning Organizer the owner is not an admin of now (ADR 0185); an
  unapproved or suspended one may change its list.

Every message is fixed text that never repeats an input.

Lock order: the Account first (``FOR NO KEY UPDATE`` in the register, so
two registrations by one Account run in turn and the limit holds;
``hold_active_account`` in the request), then a named or owning
Organizer row (``FOR NO KEY UPDATE``, so the admin and verified checks
wait for a member change, verify, or unverify that holds it ``FOR
UPDATE``), then the application row ``FOR UPDATE``: the same order as
Account deletion, which takes the Account, then its Organizers (ADR 0048).
``lock_own_application`` (the card origins, and ``apps.partners.secrets``)
takes the Account and the application, and no Organizer: neither changes
who acts for one. It reads the owner's admin role under the application's
lock, which the end of that role takes too
(``apps.partners.approval.suspend_for_former_admin``), so a change that
waited for it is refused.
"""

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from oauth2_provider.generators import generate_client_secret

from apps.accounts.addresses import has_verified_login_address
from apps.accounts.locks import hold_active_account
from apps.accounts.mfa import has_mfa
from apps.accounts.validators import normalize_email_address, normalized_email_errors
from apps.audit.models import AuditAction
from apps.audit.services import record_event, snapshot
from apps.clubs.models import Organizer
from apps.clubs.notices import (
    ORGANIZER,
    NoticeKind,
    SecurityNotice,
    account_ids,
    schedule_notice,
)
from apps.clubs.self_service import _is_admin
from apps.clubs.verification_requests import (
    NOTE_ALLOWED,
    free_text_ok,
    https_link,
)
from apps.partners.approval import clear_pending_first_approval
from apps.partners.models import CARD_FIELDS, REQUEST_FIELDS, PartnerApplication
from apps.partners.scopes import GRANTED_SCOPE_SETS, SCOPE_SETS, ScopeSet
from apps.public_ids.codes import CodeType, normalize
from config.conflicts import ConflictCode

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

NAME_MAX_LENGTH: Final = 255
PURPOSE_MAX_LENGTH: Final = 1000
REDIRECT_URIS_MAX: Final = 10
CARD_ORIGINS_MAX: Final = 10
# A host name is at most 253 characters. Longer text is never matched.
_ORIGIN_MAX_LENGTH: Final = len("https://") + 253 + len(":65535")
_HOST_LABEL: Final = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_ORIGIN: Final = re.compile(
    rf"(https?)://({_HOST_LABEL}(?:\.{_HOST_LABEL})*)(?::([1-9][0-9]{{0,4}}))?"
)
_DEFAULT_PORTS: Final = {"https": 443, "http": 80}
# Where a partner's own page runs on the sandbox's machine (ADR 0149).
_LOOPBACK_HOSTS: Final = frozenset({"localhost", "127.0.0.1"})
# The client_id column's length. django-oauth-toolkit generates letters
# and digits, but staff may set any value in the admin.
CLIENT_ID_MAX_LENGTH: Final = 255
_REQUEST_FIELDS: Final = ["requested_scope_set", *REQUEST_FIELDS]
# A raise's event also records a platform's pending first approval, which
# the raise clears.
_RAISE_SNAPSHOT: Final = [
    *_REQUEST_FIELDS,
    "first_approved_at",
    "first_approved_by",
    "first_approved_scope_set",
]

# Fixed texts, never a submitted value.
ADDRESS_NOT_VERIFIED: Final = (
    "Verify your email address before registering a partner application."
)
LIMIT_MESSAGE: Final = (
    "This account already owns as many partner applications as it may register."
)
ORGANIZER_UNKNOWN: Final = "Choose an organizer you are an admin of."
ORGANIZER_NOT_VERIFIED: Final = (
    "The organizer is not verified. Register the application without it, "
    "or ask a moderator to verify the organizer first."
)
INVALID_CARD_ORIGINS: Final = "The card origins are not valid."
INVALID_REGISTRATION: Final = "The partner application registration is not valid."
REVOKED_MESSAGE: Final = "This application is revoked. Revocation is permanent."
SUSPENDED_MESSAGE: Final = (
    "This application is suspended. It cannot ask for production access."
)
ALREADY_HELD: Final = "This application already holds the Scope Set it asks for."
ASSISTANT_NAMES_NO_SCOPE_SET: Final = (
    "This application is an AI assistant, which has no Scope Set. Ask without one."
)
ASSISTANT_ALREADY_APPROVED: Final = (
    "This application is already approved as an AI assistant."
)
NARROWER_REQUEST: Final = (
    "A request may only keep or widen the requested Scope Set: the new one "
    "must hold every scope of the one already requested."
)
NO_SCOPE_SET: Final = "Choose a Scope Set: read only, results only, or submitter."
NOT_ORGANIZER_ADMIN: Final = (
    "You are no longer an admin of this application's organizer, so it "
    "cannot ask for production access."
)
NOT_ADMIN_TO_CHANGE: Final = (
    "You are no longer an admin of this application's organizer, so you "
    "cannot change it."
)
ORGANIZER_CHANGED: Final = (
    "The application's organizer changed while you asked. Try again."
)
MFA_NEEDED: Final = (
    "Set up two-factor authentication before asking for production access."
)


class AddressNotVerified(PermissionError):
    """The Account's login address is not verified (the API's 403)."""

    def __init__(self) -> None:
        super().__init__(ADDRESS_NOT_VERIFIED)


class MFANeeded(PermissionError):
    """The owner has no MFA method (the API's 403 ``mfa_required``)."""

    def __init__(self) -> None:
        super().__init__(MFA_NEEDED)


class NotFound(LookupError):
    """The Account or the application is gone, or not the actor's (the
    API's 404). One answer for every cause."""


class Conflict(ValueError):
    """The application's state refuses the change (the API's 409). Fixed
    text, and a stable ``code`` (ADR 0102)."""

    def __init__(self, code: ConflictCode, message: str) -> None:
        super().__init__(message)
        self.code = code


class InvalidOrganizer(ValueError):
    """The named Organizer cannot own the application (the API's 422 on
    ``organizer``). Fixed text, never the code."""


class InvalidRegistration(ValueError):
    """A registration field breaks a rule the API schema also checks.
    Fixed text."""

    def __init__(self) -> None:
        super().__init__(INVALID_REGISTRATION)


class InvalidCardOrigins(ValueError):
    """A card origin breaks a rule the API schema also checks. Fixed
    text."""

    def __init__(self) -> None:
        super().__init__(INVALID_CARD_ORIGINS)


class InvalidScopeSet(ValueError):
    """The requested Scope Set is refused (the API's 422 on
    ``requested_scope_set``). Fixed text."""


@dataclass(frozen=True)
class Registration:
    """A new application, as the API schema checked it. ``organizer_code``
    is an Organizer's OPEN Code, or None for a platform. The text is
    already trimmed; ``register_application`` checks every field again."""

    name: str
    purpose: str
    requested_scope_set: ScopeSet
    security_contact_email: str
    redirect_uris: tuple[str, ...]
    organizer_code: str | None = None
    card_origins: tuple[str, ...] = ()


@dataclass(frozen=True)
class RegisteredApplication:
    """The new application and its raw client secret, shown once."""

    application: PartnerApplication
    client_secret: str


def register_application(
    *, actor: "_User", registration: Registration
) -> RegisteredApplication:
    """Register an application owned by ``actor``. See the module docstring."""
    _check_registration(registration)
    if not has_verified_login_address(actor):
        raise AddressNotVerified
    with transaction.atomic():
        # FOR NO KEY UPDATE: two registrations by one Account run in turn,
        # so the limit holds; Account deletion's FOR UPDATE waits or is
        # waited on.
        account = (
            get_user_model()
            .objects.select_for_update(no_key=True)
            .filter(pk=actor.pk, is_active=True)
            .first()
        )
        if account is None:
            raise NotFound
        organizer = _owning_organizer(account, registration.organizer_code)
        live = PartnerApplication.objects.filter(
            user_id=account.pk, revoked_at__isnull=True
        ).count()
        if live >= settings.PARTNER_APPLICATIONS_PER_ACCOUNT:
            raise Conflict(ConflictCode.CREATE_LIMIT, LIMIT_MESSAGE)
        secret = generate_client_secret()
        application = PartnerApplication(
            name=registration.name,
            user=account,
            organizer=organizer,
            client_type=PartnerApplication.CLIENT_CONFIDENTIAL,
            authorization_grant_type=PartnerApplication.GRANT_CLIENT_CREDENTIALS,
            redirect_uris=" ".join(registration.redirect_uris),
            card_origins=" ".join(registration.card_origins),
            purpose=registration.purpose,
            security_contact_email=registration.security_contact_email,
            requested_scope_set=registration.requested_scope_set,
            sharing_rules_accepted_at=timezone.now(),
            client_secret=secret,
        )
        application.save()
        if organizer is not None:
            _record_owned_registration(account, application, organizer)
    return RegisteredApplication(application=application, client_secret=secret)


def _record_owned_registration(
    account: "_User", application: PartnerApplication, organizer: Organizer
) -> None:
    """ADR 0057's record of a change to who acts for an Organizer (#430):
    one ``oauth_app.register`` Audit Event holding only the Organizer's
    OPEN Code and the requested Scope Set, and, after commit, a security
    notice to the Organizer's other active admins. In the registration's
    transaction, under the Organizer's lock."""
    record_event(
        action=AuditAction.OAUTH_APP_REGISTER,
        target=application,
        actor=account,
        after={
            "organizer": organizer.public_code,
            "requested_scope_set": application.requested_scope_set,
        },
    )
    schedule_notice(
        SecurityNotice(
            kind=NoticeKind.APPLICATION_REGISTERED,
            scope=ORGANIZER,
            scope_id=organizer.pk,
            code=organizer.public_code,
            exclude=account_ids(account),
        )
    )


def is_client_id(value: object) -> bool:
    """Whether ``value`` could be a client_id: 1 to 255 characters, as the
    column takes, with no NUL or other control or non-printable character.
    Anything else is unknown, refused before any query (a NUL would make
    Postgres fail)."""
    return (
        isinstance(value, str)
        and 1 <= len(value) <= CLIENT_ID_MAX_LENGTH
        and value.isprintable()
    )


def request_production_access(
    *, actor: "_User", client_id: str, requested_scope_set: ScopeSet | None
) -> bool:
    """Open a production access request on ``actor``'s application, or
    raise its requested Scope Set. True when it changed something. See
    the module docstring."""
    if (
        requested_scope_set is not None
        and requested_scope_set not in GRANTED_SCOPE_SETS
    ):
        raise InvalidScopeSet(NO_SCOPE_SET)
    if not has_mfa(actor):
        raise MFANeeded
    if not is_client_id(client_id):
        raise NotFound
    with transaction.atomic():
        if actor.pk is None or not hold_active_account(actor.pk):
            raise NotFound
        own = PartnerApplication.objects.filter(client_id=client_id, user_id=actor.pk)
        # The owning Organizer before the application, as registration and
        # approval take them (#430): FOR NO KEY UPDATE waits for a member
        # change, verify, or unverify, which hold it FOR UPDATE.
        organizer_id = own.values_list("organizer_id", flat=True).first()
        if organizer_id is not None:
            list(
                Organizer.objects.select_for_update(no_key=True)
                .filter(pk=organizer_id)
                .values_list("pk", flat=True)
            )
        locked = own.select_for_update().first()
        if locked is None:
            raise NotFound
        if locked.organizer_id != organizer_id:
            raise Conflict(ConflictCode.ORGANIZER_CHANGED, ORGANIZER_CHANGED)
        if locked.revoked_at is not None:
            raise Conflict(ConflictCode.APPLICATION_REVOKED, REVOKED_MESSAGE)
        if locked.suspended_at is not None:
            raise Conflict(ConflictCode.APPLICATION_SUSPENDED, SUSPENDED_MESSAGE)
        if organizer_id is not None and not _is_admin(actor.pk, organizer_id):
            # The owner still administers its owning Organizer (#430).
            raise Conflict(ConflictCode.NOT_ORGANIZER_ADMIN, NOT_ORGANIZER_ADMIN)
        wanted = _wanted_scope_set(locked, requested_scope_set)
        if locked.approved_at is not None and locked.scope_set == wanted:
            raise Conflict(
                ConflictCode.SCOPE_SET_HELD,
                ASSISTANT_ALREADY_APPROVED if locked.is_assistant else ALREADY_HELD,
            )
        if (
            locked.production_requested_at is not None
            and locked.requested_scope_set == wanted
        ):
            return False
        raised = wanted != locked.requested_scope_set
        fields = _RAISE_SNAPSHOT if raised else _REQUEST_FIELDS
        before = snapshot(locked, fields)
        if raised:
            # A raise goes back to review: a first approval named the old
            # set (the owner's decision 3).
            clear_pending_first_approval(locked)
        locked.requested_scope_set = wanted
        if locked.production_requested_at is None:
            locked.production_requested_at = timezone.now()
        locked.save(update_fields=_REQUEST_FIELDS)
        record_event(
            action=AuditAction.OAUTH_APP_REQUEST,
            target=locked,
            actor=actor,
            before=before,
            after=snapshot(locked, fields),
        )
    return True


def lock_own_application(actor: "_User", client_id: str) -> PartnerApplication:
    """``actor``'s application ``client_id``, locked ``FOR UPDATE`` after
    the Account is held, refused when revoked, and when an Organizer owns
    it that ``actor`` is not an admin of now (ADR 0185). Call inside the
    write transaction."""
    if not has_mfa(actor):
        raise MFANeeded
    if not is_client_id(client_id):
        raise NotFound
    if actor.pk is None or not hold_active_account(actor.pk):
        raise NotFound
    locked = (
        PartnerApplication.objects.select_for_update()
        .filter(client_id=client_id, user_id=actor.pk)
        .first()
    )
    if locked is None:
        raise NotFound
    if locked.revoked_at is not None:
        raise Conflict(ConflictCode.APPLICATION_REVOKED, REVOKED_MESSAGE)
    if locked.organizer_id is not None and not _is_admin(actor.pk, locked.organizer_id):
        raise Conflict(ConflictCode.NOT_ORGANIZER_ADMIN, NOT_ADMIN_TO_CHANGE)
    return locked


def set_card_origins(
    *, actor: "_User", client_id: str, origins: tuple[str, ...]
) -> None:
    """Replace the card origins of ``actor``'s application. See the module
    docstring."""
    if not _card_origins_ok(origins):
        raise InvalidCardOrigins
    with transaction.atomic():
        locked = lock_own_application(actor, client_id)
        before = locked.card_origin_list
        if before == list(origins):
            return
        locked.card_origins = " ".join(origins)
        locked.save(update_fields=list(CARD_FIELDS))
        record_event(
            action=AuditAction.OAUTH_APP_CARD_ORIGINS,
            target=locked,
            actor=actor,
            before={"card_origins": len(before)},
            after={"card_origins": len(origins)},
        )


def _wanted_scope_set(
    locked: PartnerApplication, requested: ScopeSet | None
) -> ScopeSet:
    """The Scope Set the request asks for: the given one, which keeps or
    widens the stored request, or the stored one. None for an AI assistant
    (#942), which may name none."""
    if locked.is_assistant:
        if requested is not None:
            raise InvalidScopeSet(ASSISTANT_NAMES_NO_SCOPE_SET)
        return ScopeSet.NONE
    current = locked.requested_scope_set
    if requested is None:
        if current not in GRANTED_SCOPE_SETS:
            raise InvalidScopeSet(NO_SCOPE_SET)
        return ScopeSet(current)
    if current in GRANTED_SCOPE_SETS and not (
        SCOPE_SETS[ScopeSet(current)] <= SCOPE_SETS[requested]
    ):
        raise InvalidScopeSet(NARROWER_REQUEST)
    return requested


def _owning_organizer(account: "_User", code: str | None) -> Organizer | None:
    """The Organizer ``code`` names, locked, when ``account`` is its admin
    member and it is verified; None for no code. Call under the Account
    lock."""
    if code is None:
        return None
    canonical = normalize(code, CodeType.ORGANIZER)
    # FOR NO KEY UPDATE conflicts with the FOR UPDATE that a member's
    # removal or demotion, verify, and unverify take on the Organizer
    # first, so the checks below see what they committed.
    organizer = (
        Organizer.objects.select_for_update(no_key=True)
        .filter(public_code=canonical)
        .first()
        if canonical is not None
        else None
    )
    if organizer is None or not _is_admin(account.pk, organizer.pk):
        raise InvalidOrganizer(ORGANIZER_UNKNOWN)
    if not organizer.is_verified:
        raise InvalidOrganizer(ORGANIZER_NOT_VERIFIED)
    return organizer


def _check_registration(registration: Registration) -> None:
    """Every field's rule, as the API schema checks it."""
    name = registration.name
    purpose = registration.purpose
    email = registration.security_contact_email
    uris = registration.redirect_uris
    ok = (
        isinstance(name, str)
        and len(name) >= 1
        and free_text_ok(name, max_length=NAME_MAX_LENGTH)
        and isinstance(purpose, str)
        and len(purpose) >= 1
        and free_text_ok(purpose, max_length=PURPOSE_MAX_LENGTH, allowed=NOTE_ALLOWED)
        and registration.requested_scope_set in GRANTED_SCOPE_SETS
        and isinstance(email, str)
        and email == normalize_email_address(email)
        and not normalized_email_errors(email)
        and isinstance(uris, tuple)
        and len(uris) <= REDIRECT_URIS_MAX
        and all(redirect_uri(uri) == uri for uri in uris)
        and _card_origins_ok(registration.card_origins)
    )
    if not ok:
        raise InvalidRegistration


def redirect_uri(value: object) -> str | None:
    """``value`` trimmed when it is an https link (``https_link``) with no
    fragment; else None. The API schema and the service share it."""
    link = https_link(value)
    if link is None or "#" in link:
        return None
    return link


def _card_origins_ok(origins: object) -> bool:
    """Whether ``origins`` is a list the API schema gives: at most
    ``CARD_ORIGINS_MAX``, each as ``card_origin`` gives it, none twice."""
    return (
        isinstance(origins, tuple)
        and len(origins) <= CARD_ORIGINS_MAX
        and all(card_origin(origin) == origin for origin in origins)
        and len(set(origins)) == len(origins)
    )


def card_origin(value: object) -> str | None:
    """``value`` as the exact origin of a site that may frame the
    application's rating cards (#717, ADR 0149), or None.

    ``https://``, a host name in ASCII letters, digits, hyphens, and dots
    (an internationalized one in its punycode form), and a port or none.
    The case and a default port are normalized; anything else, a trailing
    ``/`` included, is refused. The result goes into a
    ``Content-Security-Policy`` header, so it can hold no wildcard, space,
    ``;``, ``,``, or quote. Only in the local partner sandbox (ADR 0114),
    ``http`` on a loopback host is allowed too.
    """
    if (
        not isinstance(value, str)
        or len(value) > _ORIGIN_MAX_LENGTH
        # Before lower(), which turns some other letters into ASCII ones.
        or not value.isascii()
    ):
        return None
    found = _ORIGIN.fullmatch(value.lower())
    if found is None:
        return None
    scheme, host, port = found.groups()
    if scheme != "https" and not (settings.OPEN_SANDBOX and host in _LOOPBACK_HOSTS):
        return None
    if port is None or int(port) == _DEFAULT_PORTS[scheme]:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}" if int(port) <= 65535 else None
