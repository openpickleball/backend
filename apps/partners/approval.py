"""Moderator review of Partner Applications (issue #29, ADR 0064).

Approval decides whether an application may get production tokens, so it
is security-sensitive (CLAUDE.md, hard rule 8). These are the only ways
to write the review fields (``REVIEW_FIELDS``): approve, reject, suspend,
unsuspend, revoke, and set the Scope Set. The same service is the only way
to say that an application is an AI assistant (``set_assistant``).

One suspension has no moderator (ADR 0185): ``suspend_for_former_admin``
suspends the approved applications that an Organizer owns when the
Account that owns them stops being its admin, in the transaction that
ends the admin role (``OrganizerMember.access_changed``). It checks no
actor and takes no reason from a caller. That is safe because it only
takes authority away, and a moderator's ``unsuspend_application`` is the
only way back, which needs the owner to be an admin again.

Every other call takes a reason (1 to ``REASON_MAX_LENGTH`` characters) and an
actor that is an active Account with ``partners.review_partnerapplication``
and MFA (``apps.accounts.mfa.has_mfa``), read again from the database.
Under the application's row lock, the actor must not be the application's
owner (``user``) or a member, in any role, of its owning Organizer.
Otherwise ``NotAllowedToReview``, and nothing is written. A call that
breaks a state rule raises ``ApprovalRefused`` with fixed text naming
what is missing, and writes nothing. Every message is fixed text that
never repeats an input.

Each call records at most one Audit Event of its own in the same
transaction, none when it changes nothing, with ``before`` and ``after``
from ``snapshot`` of the review fields, ``is_sandbox``, and
``production_requested_at`` (never the name, purpose, contact address, or
secret), and the reason. A call that also closes an open app review
records that close as a second event (below).
Calls that may also change the Log in with OPEN or direct submission
fields add those fields to the snapshot (revocation the linking fields,
suspension and set Scope Set the direct fields); the linking and direct
approval events hold only their own fields, plus the approval's
``stage``, and the linking withdrawal's ``credentials_ended``.

Approval (``approve_application``) needs the rules of ``approval_problem``,
an open production access request among them (``production_requested_at``,
#430), and grants the requested Scope Set or a narrower one. An approval
closes the request (a platform's first approval keeps it open) and, after
commit, queues the approval email to the owner (``apps.partners.emails``).
A rejection and a revocation also close the request, and send no email.
Suspension and unsuspension leave it alone, and unsuspension needs none:
it restores the current set. Approval sets ``is_sandbox`` to False. An
application with no owning Organizer is a platform (``is_platform``) and
needs two different moderators: the first records a pending first
approval, and a second, naming the same Scope Set, completes it, while
the first moderator still may review it (else ``ApprovalRefused``: a
rejection clears the first approval and closes the request, and the owner
asks again). When the owner raises the requested Scope Set, the request
clears a pending first approval (``clear_pending_first_approval``). On an approved
application, approval only widens its Scope Set, by the same rule; the
application keeps its current set meanwhile. Read only and results only
(#678) do not hold each other, so neither approval nor set Scope Set
moves an application between them (``SCOPE_SETS_APART``): the owner asks
for submitter, approval widens to it, and set Scope Set narrows it. The
sandbox check is not a condition: ADR 0114 defers it until a hosted sandbox exists, and a local
sandbox report is advisory.

Suspension can be undone; revocation is permanent. Both end every token
of the application at once (``revoke_tokens``), and ``is_approved`` turns
false, so ``PartnerAuth``, the token endpoint, and
``apps.matches.permissions`` refuse it. Revocation also clears the Log in
with OPEN approval, and voids the application's trial matches still
waiting for confirmation, in the background (#559, ADR 0128). Both also
delete the application's remembered Link Consents (#76, ADR 0116), so
after an unsuspension every player is asked again.

Log in with OPEN (#75) needs its own approval (``LINKING_FIELDS``), at the
same bar as production approval: ``approve_linking`` needs the rules of
``linking_problem`` (production approval, not suspended or revoked, a
confidential client, or a public one for an AI assistant, at least one
redirect URI and all https, an owner
Account that is active with MFA, and, for an Organizer-owned application,
a verified owning Organizer that the owner still administers) and the
same actor rules. A platform needs two different moderators, as for
production approval; an Organizer-owned application needs one.
``withdraw_linking`` clears it and ends every token the application holds
for a player (``revoke_player_tokens``) and deletes its Link Consents.
A player who removes a linked app (#77, ADR 0117,
``apps.partners.linked_apps``) ends only their own tokens for it
(``revoke_account_tokens``).
Each records one Audit Event
(``oauth_app.linking_approve`` and ``oauth_app.linking_withdraw``) with
``before`` and ``after`` holding only the linking fields, plus ``stage``
in an approval's ``after`` and ``credentials_ended`` in a withdrawal's.

Direct submission (#554, ADR 0128) needs its own approval too
(``DIRECT_FIELDS``): ``approve_direct`` needs the rules of
``direct_problem`` (production approval, not suspended or revoked, a
Scope Set that holds ``matches:write``, a name that is not blank and has
no character a moderator cannot see, an owner Account that is active with
MFA, and, for an Organizer-owned application, a verified owning Organizer
that the owner still administers) and the same actor rules.
Every application, platform or Organizer-owned, needs two different
moderators: the first records a pending first approval, and a second
completes it while the first moderator still may review it. It sends no
email. ``withdraw_direct`` clears the approval and any pending first one
and ends no token: direct authority is read on every request
(``apps.matches.permissions.has_direct_authority``). Setting a Scope Set
without ``matches:write`` clears the direct fields, so widening it again
never restores direct authority without two new direct approvals.
Suspension clears a pending first direct approval and keeps a completed
one; unsuspension and revocation leave the direct fields as they are. The
application's trial (#557) starts at a completed direct approval:
``direct_trial_ended_at``, set by the daily trial end
(``apps.partners.trials``), is kept by a suspension and cleared with the
approval, so a withdrawal or a narrowed set followed by two new approvals
starts a new trial. Each
records one Audit Event of its own (``oauth_app.direct_approve`` and
``oauth_app.direct_withdraw``) with ``before`` and ``after`` holding only
the direct fields, plus ``stage`` in an approval's ``after``.

An AI assistant (#942, ADR 0159, ``ASSISTANT_FIELDS``) is its own kind of
application: a public client with no Scope Set, which only
``set_assistant`` marks, under the same reason and actor rules. The kind
changes only before any approval: never on an approved, suspended, or
revoked application, nor while a first approval is pending, so a review
never relied on the other kind and no token outlives a change. Marking
one makes it a public client and clears the requested Scope Set; unmarking
makes it confidential, and the owner or staff name a Scope Set again. An open
production access request stays open. It records one
``oauth_app.assistant`` event with ``is_assistant``, ``client_type``, and
``requested_scope_set``. An assistant is then approved by every rule above
but the Scope Set's: production approval names none, set Scope Set is
refused, and Log in with OPEN needs a public client instead of a
confidential one. Nothing but an assistant is ever approved with no Scope
Set, and an assistant never gets the direct submission approval, which
needs ``matches:write``.

``read_client_document`` (#943) gives an assistant the client id and the
return addresses of its client ID metadata document
(``apps.partners.client_documents``), under the same reason and actor
rules. Only this call reads one, before its transaction. The address may be
set or changed only before any approval and while the production access
request is open, because the owner's own operations cannot name a client id
that is a web address. The return addresses are written only while no
review relies on them: no first production approval, and no Log in with
OPEN approval or pending first one. Otherwise a document that changed is
refused and nothing changes: a moderator withdraws Log in with OPEN, reads
it again, and it is approved again. It records one
``oauth_app.client_document`` event with ``client_id`` and
``redirect_uris``, and nothing when the document says what is stored. An
application with one stays an assistant. Rejecting one that was never
approved gives it a generated client id again.

An app review (#560, ADR 0128, ``apps.partners.reviews``) is cleared with
``clear_application_review``, under the same reason and actor rules, with
one ``application_review.close`` event. Revocation, ``withdraw_direct``,
and a Scope Set without ``matches:write`` close an open one in their own
transaction, with that event besides their own; a suspension leaves it
open. The application row is locked
before the review row, as the flag count that opens one does.

The four approving calls (``approve_application``,
``unsuspend_application``, ``approve_linking``, and ``approve_direct``)
take ``reviewed``, the ``review_version`` the moderator's page showed
(#631). Under the application's row lock, before any rule or write, a
value other than the stored row's version (anything but an ASCII string
of a version's length included) raises ``ApprovalRefused``
(``CHANGED_SINCE_REVIEW``), writing nothing and recording no Audit
Event, so a rename or a new redirect URI saved after the moderator's
page loaded is never approved unseen. None skips the check for code
callers; the admin always passes one.
"""

import hmac
import json
import unicodedata
from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from oauth2_provider.generators import generate_client_id
from oauth2_provider.models import (
    get_access_token_model,
    get_device_grant_model,
    get_grant_model,
    get_id_token_model,
    get_refresh_token_model,
)

from apps.accounts.mfa import has_mfa
from apps.audit.admin_actions import REASON_MAX_LENGTH
from apps.audit.models import AuditAction
from apps.audit.services import record_event, snapshot
from apps.clubs.models import Organizer, OrganizerMember
from apps.clubs.notices import (
    ORGANIZER,
    NoticeKind,
    SecurityNotice,
    schedule_notice,
    subject_told,
)
from apps.clubs.self_service import _is_admin
from apps.partners.client_documents import (
    DocumentRefused,
    address_problem,
    is_document_address,
    read_document,
)
from apps.partners.emails import send_approval_email
from apps.partners.models import (
    ASSISTANT_FIELDS,
    DIRECT_FIELDS,
    LINKING_FIELDS,
    NOT_IN_FULL_SAVE,
    REQUEST_FIELDS,
    REVIEW_PERMISSION,
    ApplicationReview,
    LinkConsent,
    PartnerApplication,
    ReviewCloseRule,
)
from apps.partners.reviews import close_open_reviews, close_review
from apps.partners.scopes import GRANTED_SCOPE_SETS, SCOPE_SETS, Scope, ScopeSet

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser, _User

    from apps.audit.access import Actor

__all__ = [
    "CHANGED_SINCE_REVIEW",
    "NO_REQUEST",
    "OWNER_NOT_ORGANIZER_ADMIN",
    "REVIEW_PERMISSION",
    "ApprovalOutcome",
    "ApprovalRefused",
    "ApprovalStage",
    "NotAllowedToReview",
    "approval_problem",
    "approve_application",
    "approve_direct",
    "approve_linking",
    "clear_application_review",
    "clear_pending_first_approval",
    "direct_first_counts",
    "direct_problem",
    "direct_state_problem",
    "is_platform",
    "linking_problem",
    "may_review_application",
    "read_client_document",
    "reject_application",
    "review_version",
    "revoke_account_tokens",
    "revoke_application",
    "revoke_player_tokens",
    "revoke_tokens",
    "set_assistant",
    "set_scope_set",
    "suspend_application",
    "suspend_for_former_admin",
    "unsuspend_application",
    "withdraw_direct",
    "withdraw_linking",
]


class ApprovalStage(StrEnum):
    """Which approval an ``oauth_app.approve`` event records."""

    SINGLE = "single"
    FIRST = "first"
    FINAL = "final"


class ApprovalOutcome(StrEnum):
    """What ``approve_application`` did."""

    APPROVED = "approved"
    FIRST_RECORDED = "first_recorded"
    UNCHANGED = "unchanged"


class NotAllowedToReview(PermissionError):
    """The actor may not review this application. Fixed text."""


class ApprovalRefused(ValueError):
    """The application's state does not allow the action. Fixed text naming
    what is missing."""


# The review fields, is_sandbox, and the production access request: never
# a name, purpose, contact, or secret.
_SNAPSHOT_FIELDS = [
    "approved_at",
    "approved_by",
    "scope_set",
    "is_sandbox",
    "first_approved_at",
    "first_approved_by",
    "first_approved_scope_set",
    "suspended_at",
    "revoked_at",
    "production_requested_at",
]
# The Log in with OPEN approval (#75): the only fields its events hold.
_LINKING_SNAPSHOT_FIELDS = list(LINKING_FIELDS)
_LINKING_APPROVE_FIELDS = ["linking_approved_at", "linking_approved_by"]
_LINKING_FIRST_FIELDS = ["linking_first_approved_at", "linking_first_approved_by"]
# The direct submission approval (#554): the only fields its events hold.
_DIRECT_SNAPSHOT_FIELDS = list(DIRECT_FIELDS)
_DIRECT_FIRST_FIELDS = ["direct_first_approved_at", "direct_first_approved_by"]
# What marking an application an AI assistant writes (#942), and the only
# fields its event holds.
_ASSISTANT_SNAPSHOT_FIELDS = [*ASSISTANT_FIELDS, "client_type", "requested_scope_set"]
# What reading a client ID metadata document writes (#943), and the only
# fields its event holds.
_DOCUMENT_FIELDS = ["client_id", "redirect_uris"]
_FIRST_FIELDS = ["first_approved_at", "first_approved_by", "first_approved_scope_set"]
_APPROVE_FIELDS = ["approved_at", "approved_by", "scope_set", "is_sandbox"]
# A revocation also clears the Log in with OPEN approval, so its event
# holds the linking fields too.
_REVOKE_SNAPSHOT_FIELDS = [*_SNAPSHOT_FIELDS, *_LINKING_SNAPSHOT_FIELDS]
# Suspension and set Scope Set may clear direct fields (#554), so their
# events hold them too.
_DIRECT_CHANGE_SNAPSHOT_FIELDS = [*_SNAPSHOT_FIELDS, *_DIRECT_SNAPSHOT_FIELDS]
# Every field _copy gives the caller's instance.
_COPIED_FIELDS = frozenset([*_REVOKE_SNAPSHOT_FIELDS, *_DIRECT_SNAPSHOT_FIELDS])

# Fixed texts, never a submitted value.
REASON_MESSAGE = f"Give a reason of at most {REASON_MAX_LENGTH} characters."
SCOPE_SET_MESSAGE = "Choose a Scope Set: read only, results only, or submitter."
NOT_ALLOWED = (
    "Only an active Account with permission and two-factor authentication "
    "can review partner applications."
)
CONFLICT = (
    "The owner of an application, or a member of its organizer, cannot review it."
)
SAME_MODERATOR = "A platform needs a second approval from a different moderator."
REVOKED = "This application is revoked. Revocation is permanent."
SUSPENDED = "This application is suspended. Unsuspend it first."
NOT_REQUESTED = "The application has not requested a Scope Set."
WIDER_THAN_REQUESTED = "The Scope Set holds a scope the application did not request."
ORGANIZER_NOT_VERIFIED = "The owning organizer is not verified."
REDIRECT_NOT_HTTPS = "Every redirect URI must use https."
NO_SECURITY_CONTACT = "The application has no security contact address."
NO_SHARING_RULES = "The partner has not accepted the sharing rules."
OWNER_NOT_ORGANIZER_ADMIN = (
    "The owner account is no longer an admin of the owning organizer."
)
# The reason of a suspension with no moderator (ADR 0185).
FORMER_ADMIN_REASON = (
    "The application's owner is no longer an admin of the organizer that owns it."
)
ORGANIZER_CHANGED = (
    "The application's owning organizer changed during the review. Try again."
)
OWNER_PROBLEM = (
    "The owner account must exist, be active, and have two-factor authentication."
)
FIRST_SCOPE_SET_DIFFERS = (
    "The second approval must name the same Scope Set as the first. To "
    "change it, reject the first approval: that closes the request, and the "
    "owner asks again."
)
FIRST_STALE = (
    "The first approval no longer counts. Reject it: that closes the "
    "request, and the owner asks for production access again."
)
NARROWER_BY_APPROVAL = (
    "Approval only widens a Scope Set. Use set Scope Set to narrow it."
)
REJECT_APPROVED = (
    "An approved application with no pending approval or open request is "
    "not rejected: suspend or revoke it instead."
)
NO_REQUEST = "The owner has not asked for production access."
NOT_APPROVED = "Only an approved application can be changed this way."
SCOPE_SET_WIDENS = "Set Scope Set only narrows a Scope Set. Approve to widen it."
SCOPE_SETS_APART = (
    "Neither Scope Set holds the other. Once the owner has asked for "
    "submitter, approve submitter, then narrow it with set Scope Set."
)
LINKING_NEEDS_APPROVAL = "Log in with OPEN needs production approval first."
LINKING_NOT_CONFIDENTIAL = "Log in with OPEN needs a confidential client."
LINKING_NO_REDIRECT_URI = "Log in with OPEN needs at least one redirect URI."
LINKING_FIRST_STALE = (
    "The first Log in with OPEN approval no longer counts. Withdraw it, "
    "then two moderators approve again."
)
DIRECT_NEEDS_APPROVAL = "Direct submission needs production approval first."
DIRECT_NEEDS_MATCHES_WRITE = (
    "Direct submission needs a Scope Set that holds matches:write."
)
DIRECT_NO_NAME = "Give the application a name first: it is shown on its direct matches."
DIRECT_NAME_CHARACTERS = (
    "The application's name has an invisible, text direction, or line break "
    "character, and players see the name on its direct matches. Withdraw any "
    "direct submission approval, pending or complete, then edit the name."
)
DIRECT_SAME_MODERATOR = (
    "Direct submission needs a second approval from a different moderator."
)
DIRECT_FIRST_STALE = (
    "The first direct submission approval no longer counts. Withdraw it, "
    "then two moderators approve again."
)
ASSISTANT_NO_SCOPE_SET = "An AI assistant has no Scope Set. Leave it blank."
ASSISTANT_NOT_PUBLIC = "An AI assistant must be a public client."
ASSISTANT_SETTLED = (
    "Whether an application is an AI assistant cannot change once it is approved."
)
ASSISTANT_PENDING = (
    "Whether an application is an AI assistant cannot change while its first "
    "approval is pending. Reject it first."
)
ASSISTANT_HAS_DOCUMENT = (
    "This application's client id is the address of its client ID metadata "
    "document, which only an AI assistant has."
)
DOCUMENT_NOT_ASSISTANT = (
    "Only an AI assistant has a client ID metadata document. Mark it as one first."
)
DOCUMENT_NO_ADDRESS = (
    "Give the address of its client ID metadata document: it has none yet."
)
DOCUMENT_ADDRESS_SETTLED = (
    "The address of the client ID metadata document cannot be set or changed "
    "once the application has an approval, a first one included."
)
DOCUMENT_ADDRESS_TAKEN = "Another application has this address as its client id."
DOCUMENT_CHANGED = (
    "The document lists other return addresses than the approved ones. Nothing "
    "was changed. To use them, complete a pending production approval, "
    "withdraw Log in with OPEN (which ends its players' tokens), read the "
    "document again, and approve Log in with OPEN again."
)
CHANGED_SINCE_REVIEW = (
    "The application changed after your page loaded. Reload the page and "
    "review it again."
)

# review_version's key salt, and the fields a full save writes that it
# leaves out: the owner rotates the secret, which is never shown, and
# every admin save bumps ``updated``, even one that changes nothing.
_REVIEW_VERSION_SALT = "apps.partners.approval.review_version"
_NOT_REVIEWED = frozenset({"client_secret", "updated"})


# Characters that show as nothing, or change how the text around them shows:
# controls and lone surrogates, which registration refuses too, then format
# characters (zero width, text direction) and line and paragraph separators.
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cs", "Cf", "Zl", "Zp"})


def is_platform(application: PartnerApplication) -> bool:
    """True for an application with no owning Organizer (ADR 0064)."""
    return application.organizer_id is None


def review_version(application: PartnerApplication) -> str:
    """A keyed digest of what a moderator reviews on ``application`` (#631).

    Every field a full save writes (not in ``NOT_IN_FULL_SAVE``), except
    the client secret and ``updated``, and whether it is an AI assistant
    (#942): the name, redirect URIs, client
    type, owner, Organizer, purpose, security contact, requested Scope
    Set, the sharing rules date, and the rest. So a staff edit changes it,
    and the review state, which the service's own rules cover, does not.
    Keyed with ``SECRET_KEY`` (``salted_hmac``), so it reveals nothing of
    the values; a key rotation refuses a page loaded before it, once.
    Reads only.
    """
    values = [
        [field.attname, _version_value(field.value_from_object(application))]
        for field in PartnerApplication._meta.concrete_fields
        if (field.name not in NOT_IN_FULL_SAVE and field.name not in _NOT_REVIEWED)
        or field.name in ASSISTANT_FIELDS
    ]
    digest: str = salted_hmac(
        _REVIEW_VERSION_SALT,
        json.dumps(values, separators=(",", ":")),
        algorithm="sha256",
    ).hexdigest()
    return digest


def _version_value(value: object) -> str | None:
    """A field's value as text, the same for an instance and its reload."""
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return str(value.isoformat())
    return str(value)


def _check_reviewed(locked: PartnerApplication, reviewed: str | None) -> None:
    """Refuse when ``reviewed`` is given and is not the locked row's
    ``review_version``: the application changed after the moderator's page
    loaded. Call under the row lock, before any rule or write."""
    if reviewed is None:
        return
    current = review_version(locked)
    # Anything but an ASCII string of a version's length is refused before
    # the comparison, which needs bytes (a lone surrogate cannot encode).
    if (
        not isinstance(reviewed, str)
        or not reviewed.isascii()
        or len(reviewed) != len(current)
        or not hmac.compare_digest(reviewed.encode(), current.encode())
    ):
        raise ApprovalRefused(CHANGED_SINCE_REVIEW)


def approval_problem(application: PartnerApplication, scope_set: str) -> str | None:
    """Why ``application`` may not be approved with ``scope_set`` now, as
    fixed text, or None. Every approval rule but the actor's. Reads only.
    """
    return _approval_problem(
        application, scope_set, suspended_ok=False, needs_request=True
    )


def linking_problem(application: PartnerApplication) -> str | None:
    """Why ``application`` may not get the Log in with OPEN approval now,
    as fixed text, or None. Every rule but the actor's. Reads only."""
    if application.revoked_at is not None:
        return REVOKED
    if application.suspended_at is not None:
        return SUSPENDED
    if application.approved_at is None:
        return LINKING_NEEDS_APPROVAL
    if application.is_assistant:
        if application.client_type != PartnerApplication.CLIENT_PUBLIC:
            return ASSISTANT_NOT_PUBLIC
    elif application.client_type != PartnerApplication.CLIENT_CONFIDENTIAL:
        return LINKING_NOT_CONFIDENTIAL
    uris = application.redirect_uris.split()
    if not uris:
        return LINKING_NO_REDIRECT_URI
    if not all(_is_https(uri) for uri in uris):
        return REDIRECT_NOT_HTTPS
    if not _owner_ok(application):
        return OWNER_PROBLEM
    return _organizer_problem(application)


def direct_problem(application: PartnerApplication) -> str | None:
    """Why ``application`` may not get the direct submission approval now
    (#554, ADR 0128), as fixed text, or None. Every rule but the actor's.
    Reads only. No sandbox rule: ``has_direct_authority`` reads the
    application's own (``is_approved``'s) at each request.

    The state rules (``direct_state_problem``) come first; the rest are
    approval-time rules, checked only when moderators approve."""
    state = direct_state_problem(application)
    if state is not None:
        return state
    if not application.name.strip():
        # Shown on its direct matches, and read-only once approved.
        return DIRECT_NO_NAME
    if _has_hidden_characters(application.name):
        # The moderators judge the name by reading it, then it is public.
        return DIRECT_NAME_CHARACTERS
    if not _owner_ok(application):
        return OWNER_PROBLEM
    return _organizer_problem(application)


def _has_hidden_characters(name: str) -> bool:
    """Whether ``name`` may show differently from what it holds (#561).

    Only direct submission asks this. Registration does not: some scripts
    and joined emoji need these characters, and most applications never
    submit directly."""
    return any(unicodedata.category(char) in _HIDDEN_CATEGORIES for char in name)


def direct_first_counts(application: PartnerApplication) -> bool:
    """Whether a pending first direct submission approval's moderator
    still may review ``application`` (active, with the permission and MFA,
    not now its owner or a member of its owning Organizer): the rule a
    second approval checks under the lock. False with none pending. Reads
    only."""
    if application.direct_first_approved_by_id is None:
        return False
    first = _reviewer(application.direct_first_approved_by_id)
    return first is not None and not _conflicts(application, first)


def direct_state_problem(application: PartnerApplication) -> str | None:
    """The first state rule of ``direct_problem`` that fails, as fixed
    text, or None. These are the rules that end direct authority while
    they fail (revoked, suspended, no production approval, no
    ``matches:write``); the approval-time rules (owner, Organizer, name)
    do not end an approval in force (#554, the owner's decision). Reads
    only."""
    if application.revoked_at is not None:
        return REVOKED
    if application.suspended_at is not None:
        return SUSPENDED
    if application.approved_at is None:
        return DIRECT_NEEDS_APPROVAL
    if Scope.MATCHES_WRITE not in _granted_scopes(application.scope_set):
        return DIRECT_NEEDS_MATCHES_WRITE
    return None


def approve_application(
    application: PartnerApplication,
    *,
    actor: "_User | AnonymousUser",
    scope_set: str,
    reason: str,
    reviewed: str | None = None,
) -> ApprovalOutcome:
    """Approve ``application`` with ``scope_set``, or record a platform's
    first approval. ``scope_set`` is blank for an AI assistant (#942), and
    only for one. See the module docstring for the rules."""
    # Whether it may be blank is told under the lock.
    granted = ScopeSet.NONE if scope_set == "" else _check_scope_set(scope_set)
    reason = _check_reason(reason)
    account = _check_actor(actor)
    with transaction.atomic():
        locked = _lock(application, account, with_organizer=True)
        _check_reviewed(locked, reviewed)
        if locked.revoked_at is not None:
            raise ApprovalRefused(REVOKED)
        if locked.suspended_at is not None:
            raise ApprovalRefused(SUSPENDED)
        if granted == ScopeSet.NONE and not locked.is_assistant:
            raise ApprovalRefused(SCOPE_SET_MESSAGE)
        if granted != ScopeSet.NONE and locked.is_assistant:
            raise ApprovalRefused(ASSISTANT_NO_SCOPE_SET)
        if locked.approved_at is not None:
            current = locked.scope_set
            if current == granted:
                return ApprovalOutcome.UNCHANGED
            if _apart(current, granted):
                raise ApprovalRefused(SCOPE_SETS_APART)
            if current in GRANTED_SCOPE_SETS and not (
                SCOPE_SETS[ScopeSet(current)] < SCOPE_SETS[granted]
            ):
                raise ApprovalRefused(NARROWER_BY_APPROVAL)
        problem = approval_problem(locked, granted)
        if problem is not None:
            raise ApprovalRefused(problem)
        before = snapshot(locked, _SNAPSHOT_FIELDS)
        now = timezone.now()
        if is_platform(locked) and locked.first_approved_at is None:
            locked.first_approved_at = now
            locked.first_approved_by = account
            locked.first_approved_scope_set = granted
            locked.save(update_fields=_FIRST_FIELDS)
            stage = ApprovalStage.FIRST
            outcome = ApprovalOutcome.FIRST_RECORDED
        else:
            if is_platform(locked):
                if locked.first_approved_by_id == account.pk:
                    raise NotAllowedToReview(SAME_MODERATOR)
                if locked.first_approved_scope_set != granted:
                    raise ApprovalRefused(FIRST_SCOPE_SET_DIFFERS)
                if not _first_still_counts(locked):
                    raise ApprovalRefused(FIRST_STALE)
                stage = ApprovalStage.FINAL
            else:
                stage = ApprovalStage.SINGLE
            locked.approved_at = now
            locked.approved_by = account
            locked.scope_set = granted
            locked.is_sandbox = False
            _clear_first(locked)
            # Approval is the decision on the request, a narrower grant
            # included: the owner may ask again.
            locked.production_requested_at = None
            locked.save(
                update_fields=[*_APPROVE_FIELDS, *_FIRST_FIELDS, *REQUEST_FIELDS]
            )
            outcome = ApprovalOutcome.APPROVED
            # After commit, so a rolled back approval sends nothing (#430).
            transaction.on_commit(partial(send_approval_email, locked.pk))
        record_event(
            action=AuditAction.OAUTH_APP_APPROVE,
            target=locked,
            actor=account,
            before=before,
            after={**snapshot(locked, _SNAPSHOT_FIELDS), "stage": stage.value},
            reason=reason,
        )
    _copy(locked, application)
    return outcome


def reject_application(
    application: PartnerApplication,
    *,
    actor: "_User | AnonymousUser",
    reason: str,
) -> bool:
    """Reject the application's request for approval or a wider Scope Set,
    clearing any pending first approval and closing an open production
    access request, and record ``oauth_app.reject``.

    The owner may ask again. So an AI assistant that was never approved and
    whose client id is the address of its client ID metadata document gets a
    new generated one (#943): the owner's operations cannot ask for a client
    id that is a web address, and the address would stay taken. The event
    then holds ``client_id`` before and after. Refused for a revoked application, and for
    an approved one with no pending first approval and no open request
    (suspend or revoke it instead). Always records the rejection, which
    is the decision.
    """
    reason = _check_reason(reason)
    account = _check_actor(actor)
    with transaction.atomic():
        locked = _lock(application, account)
        if locked.revoked_at is not None:
            raise ApprovalRefused(REVOKED)
        if (
            locked.approved_at is not None
            and locked.first_approved_at is None
            and locked.production_requested_at is None
        ):
            raise ApprovalRefused(REJECT_APPROVED)
        before = snapshot(locked, _SNAPSHOT_FIELDS)
        if (
            locked.first_approved_at is not None
            or locked.production_requested_at is not None
        ):
            _clear_first(locked)
            locked.production_requested_at = None
            locked.save(update_fields=[*_FIRST_FIELDS, *REQUEST_FIELDS])
        changed: dict[str, str] = {}
        if locked.approved_at is None and is_document_address(locked.client_id):
            before["client_id"] = locked.client_id
            locked.client_id = generate_client_id()
            locked.save(update_fields=["client_id"])
            changed["client_id"] = locked.client_id
        _record(
            AuditAction.OAUTH_APP_REJECT, locked, account, before, reason, **changed
        )
    _copy(locked, application)
    application.client_id = locked.client_id
    return True


def suspend_application(
    application: PartnerApplication,
    *,
    actor: "_User | AnonymousUser",
    reason: str,
) -> bool:
    """Suspend an approved application: end every token, block new ones,
    clear any pending first approval and any pending first direct
    submission approval (#554; a completed one stays), and delete its Link
    Consents (#76). False, recording nothing, when it is already
    suspended."""
    reason = _check_reason(reason)
    account = _check_actor(actor)
    with transaction.atomic():
        locked = _lock(application, account)
        if locked.revoked_at is not None:
            raise ApprovalRefused(REVOKED)
        if locked.approved_at is None:
            raise ApprovalRefused(NOT_APPROVED)
        if locked.suspended_at is not None:
            return False
        _suspend(locked, actor=account, reason=reason)
    _copy(locked, application)
    return True


def _suspend(locked: PartnerApplication, *, actor: "Actor", reason: str) -> None:
    """Suspend an approved application and record it. Call inside the
    caller's transaction, under the application's row lock."""
    before = snapshot(locked, _DIRECT_CHANGE_SNAPSHOT_FIELDS)
    locked.suspended_at = timezone.now()
    _clear_first(locked)
    _clear_direct_first(locked)
    locked.save(update_fields=["suspended_at", *_FIRST_FIELDS, *_DIRECT_FIRST_FIELDS])
    ended = revoke_tokens(locked)
    delete_link_consents(locked)
    record_event(
        action=AuditAction.OAUTH_APP_SUSPEND,
        target=locked,
        actor=actor,
        before=before,
        after={
            **snapshot(locked, _DIRECT_CHANGE_SNAPSHOT_FIELDS),
            "credentials_ended": ended,
        },
        reason=reason,
    )


def suspend_for_former_admin(
    organizer_id: int, account_id: int, *, actor: "Actor"
) -> int:
    """Suspend each approved application that the Organizer owns and the
    Account registered, now that the Account is no longer its admin (ADR
    0185). Returns how many.

    Only ``OrganizerMember.access_changed`` calls it, in the transaction
    that ends the admin role, with the actor of that change. It checks no
    moderator (see the module docstring). Each suspension is recorded like
    a moderator's, with ``FORMER_ADMIN_REASON``, and tells the
    Organizer's admins, the actor included, and the former one unless they
    are the actor or their Account is not active.

    Every application of the pair is locked, in id order, whatever its
    state: a moderator's call that holds one is waited for, and the state
    it leaves is the one read here. The Organizer comes before them, as in
    ``_lock``: each caller holds it (``AUDIT_LOCK_FIRST``).
    """
    suspended = 0
    with transaction.atomic():
        applications = list(
            PartnerApplication.objects.select_for_update()
            .filter(organizer_id=organizer_id, user_id=account_id)
            .order_by("pk")
        )
        for locked in applications:
            if (
                locked.approved_at is None
                or locked.suspended_at is not None
                or locked.revoked_at is not None
            ):
                continue
            _suspend(locked, actor=actor, reason=FORMER_ADMIN_REASON)
            suspended += 1
        if suspended:
            code = Organizer.objects.values_list("public_code", flat=True).get(
                pk=organizer_id
            )
            for _ in range(suspended):
                schedule_notice(
                    SecurityNotice(
                        kind=NoticeKind.APPLICATION_SUSPENDED,
                        scope=ORGANIZER,
                        scope_id=organizer_id,
                        code=code,
                        told=subject_told(actor, account_id),
                    )
                )
    return suspended


def unsuspend_application(
    application: PartnerApplication,
    *,
    actor: "_User | AnonymousUser",
    reason: str,
    reviewed: str | None = None,
) -> bool:
    """Lift a suspension, once the application meets the approval rules for
    its current Scope Set. One moderator, a platform too. Ends every token
    again first, so a token stored by a request that raced the suspension
    never works. False, recording nothing, when it is not suspended."""
    reason = _check_reason(reason)
    account = _check_actor(actor)
    with transaction.atomic():
        locked = _lock(application, account, with_organizer=True)
        _check_reviewed(locked, reviewed)
        if locked.revoked_at is not None:
            raise ApprovalRefused(REVOKED)
        if locked.suspended_at is None:
            return False
        # It restores the current set, not a new grant: no open request
        # is needed.
        problem = _approval_problem(
            locked, locked.scope_set, suspended_ok=True, needs_request=False
        )
        if problem is not None:
            raise ApprovalRefused(problem)
        before = snapshot(locked, _SNAPSHOT_FIELDS)
        locked.suspended_at = None
        locked.save(update_fields=["suspended_at"])
        # A token request that loaded the application as approved before
        # the suspension committed may have stored its token after the
        # suspension ended every token: end it too.
        ended = revoke_tokens(locked)
        _record(
            AuditAction.OAUTH_APP_UNSUSPEND,
            locked,
            account,
            before,
            reason,
            credentials_ended=ended,
        )
    _copy(locked, application)
    return True


def revoke_application(
    application: PartnerApplication,
    *,
    actor: "_User | AnonymousUser",
    reason: str,
) -> bool:
    """Revoke the application for good: clear approval, the Scope Set, any
    first approval, suspension, an open production access request, and
    the Log in with OPEN approval, end every token, delete its Link
    Consents (#76), and close its open app review (#560). False,
    recording nothing, when it is already revoked.

    Its trial matches still waiting for confirmation are voided in the
    background (#559, ADR 0128): when it may have one, the run is stored
    in this transaction and queued on commit. The row lock held here comes
    last in the match services' lock order, so nothing here locks a Match."""
    # Imported here: apps.matches imports this app's models.
    from apps.matches.tasks import queue_bulk_void
    from apps.matches.workflow import start_revocation_void

    reason = _check_reason(reason)
    account = _check_actor(actor)
    with transaction.atomic():
        locked = _lock(application, account)
        if locked.revoked_at is not None:
            return False
        before = snapshot(locked, _REVOKE_SNAPSHOT_FIELDS)
        locked.revoked_at = timezone.now()
        locked.approved_at = None
        locked.approved_by = None
        locked.scope_set = ScopeSet.NONE
        locked.suspended_at = None
        locked.production_requested_at = None
        _clear_first(locked)
        _clear_linking(locked)
        locked.save(
            update_fields=[
                "revoked_at",
                "approved_at",
                "approved_by",
                "scope_set",
                "suspended_at",
                *_FIRST_FIELDS,
                *REQUEST_FIELDS,
                *_LINKING_SNAPSHOT_FIELDS,
            ]
        )
        run = start_revocation_void(locked, actor=account, reason=reason)
        if run is not None:
            queue_bulk_void(run)
        close_open_reviews(
            locked,
            actor=account,
            reason=reason,
            rule=ReviewCloseRule.APPLICATION_REVOKED,
        )
        ended = revoke_tokens(locked)
        delete_link_consents(locked)
        record_event(
            action=AuditAction.OAUTH_APP_REVOKE,
            target=locked,
            actor=account,
            before=before,
            after={
                **snapshot(locked, _REVOKE_SNAPSHOT_FIELDS),
                "credentials_ended": ended,
            },
            reason=reason,
        )
    _copy(locked, application)
    return True


def set_assistant(
    application: PartnerApplication,
    *,
    actor: "_User | AnonymousUser",
    assistant: bool,
    reason: str,
) -> bool:
    """Say that ``application`` is an AI assistant (#942, ADR 0159), or is
    not. False, recording nothing, when that is what it is.

    Refused once it is revoked or approved (suspended included), and while
    a first approval is pending. See the module docstring."""
    reason = _check_reason(reason)
    account = _check_actor(actor)
    with transaction.atomic():
        locked = _lock(application, account)
        if locked.revoked_at is not None:
            raise ApprovalRefused(REVOKED)
        if locked.approved_at is not None:
            raise ApprovalRefused(ASSISTANT_SETTLED)
        if locked.first_approved_at is not None:
            raise ApprovalRefused(ASSISTANT_PENDING)
        if locked.is_assistant == assistant:
            return False
        if is_document_address(locked.client_id):
            raise ApprovalRefused(ASSISTANT_HAS_DOCUMENT)
        before = snapshot(locked, _ASSISTANT_SNAPSHOT_FIELDS)
        locked.is_assistant = assistant
        locked.client_type = (
            PartnerApplication.CLIENT_PUBLIC
            if assistant
            else PartnerApplication.CLIENT_CONFIDENTIAL
        )
        locked.requested_scope_set = ScopeSet.NONE
        locked.save(update_fields=_ASSISTANT_SNAPSHOT_FIELDS)
        record_event(
            action=AuditAction.OAUTH_APP_ASSISTANT,
            target=locked,
            actor=account,
            before=before,
            after=snapshot(locked, _ASSISTANT_SNAPSHOT_FIELDS),
            reason=reason,
        )
    for name in _ASSISTANT_SNAPSHOT_FIELDS:
        setattr(application, name, getattr(locked, name))
    _copy(locked, application)
    return True


def read_client_document(
    application: PartnerApplication,
    *,
    actor: "_User | AnonymousUser",
    address: str,
    reason: str,
) -> bool:
    """Read an AI assistant's client ID metadata document at ``address``, or
    at the one it has when ``address`` is blank, and store its address as
    the client id and its return addresses (#943, ADR 0159). False,
    recording nothing, when it says what is stored.

    Call it with no transaction open: it waits for another host. The actor
    and the state are checked before the document is read, and again under
    the lock. See the module docstring."""
    reason = _check_reason(reason)
    account = _check_actor(actor)
    seen = PartnerApplication.objects.get(pk=application.pk)
    if _conflicts(seen, account):
        raise NotAllowedToReview(CONFLICT)
    wanted = address.strip() or seen.client_id
    if not is_document_address(wanted) and not address.strip():
        # Its state first: an application that can have none needs no address.
        raise ApprovalRefused(
            _document_problem(seen, seen.client_id) or DOCUMENT_NO_ADDRESS
        )
    problem = address_problem(wanted) or _document_problem(seen, wanted)
    if problem is not None:
        raise ApprovalRefused(problem)
    try:
        uris = read_document(wanted)
    except DocumentRefused as refused:
        raise ApprovalRefused(str(refused)) from None
    with transaction.atomic():
        locked = _lock(application, account)
        if locked.client_id != seen.client_id:
            raise ApprovalRefused(CHANGED_SINCE_REVIEW)
        problem = _document_problem(locked, wanted)
        if problem is not None:
            raise ApprovalRefused(problem)
        same_addresses = set(locked.redirect_uris.split()) == set(uris)
        if same_addresses and locked.client_id == wanted:
            return False
        if not same_addresses and _addresses_reviewed(locked):
            raise ApprovalRefused(DOCUMENT_CHANGED)
        before = snapshot(locked, _DOCUMENT_FIELDS)
        locked.client_id = wanted
        if not same_addresses:
            locked.redirect_uris = " ".join(uris)
        try:
            with transaction.atomic():
                locked.save(update_fields=_DOCUMENT_FIELDS)
        except IntegrityError:
            # Another application got this client id since the check.
            raise ApprovalRefused(DOCUMENT_ADDRESS_TAKEN) from None
        record_event(
            action=AuditAction.OAUTH_APP_CLIENT_DOCUMENT,
            target=locked,
            actor=account,
            before=before,
            after=snapshot(locked, _DOCUMENT_FIELDS),
            reason=reason,
        )
    for name in _DOCUMENT_FIELDS:
        setattr(application, name, getattr(locked, name))
    return True


def _document_problem(application: PartnerApplication, address: str) -> str | None:
    """Why ``application`` may not get the client ID metadata document at
    ``address`` now, as fixed text, or None. Reads only."""
    if application.revoked_at is not None:
        return REVOKED
    if not application.is_assistant:
        return DOCUMENT_NOT_ASSISTANT
    if address == application.client_id:
        return None
    if application.approved_at is not None or application.first_approved_at is not None:
        return DOCUMENT_ADDRESS_SETTLED
    if application.production_requested_at is None:
        return NO_REQUEST
    return DOCUMENT_ADDRESS_TAKEN if _address_taken(application, address) else None


def _address_taken(application: PartnerApplication, address: str) -> bool:
    return (
        PartnerApplication.objects.filter(client_id=address)
        .exclude(pk=application.pk)
        .exists()
    )


def _addresses_reviewed(application: PartnerApplication) -> bool:
    """Whether a review relies on the return addresses: a pending first
    production approval, or a Log in with OPEN approval or a pending first
    one."""
    return (
        application.first_approved_at is not None
        or application.linking_approved_at is not None
        or application.linking_first_approved_at is not None
    )


def set_scope_set(
    application: PartnerApplication,
    *,
    actor: "_User | AnonymousUser",
    scope_set: str,
    reason: str,
) -> bool:
    """Narrow an approved application's Scope Set, or fill an empty one
    (an application approved before #28), within its requested set.

    Never widens a non-empty set: that is approval. Never moves between
    two sets that do not hold each other (#678). Refused for an AI
    assistant, which has none (#942). Clears any pending first approval. A set without ``matches:write`` also clears the
    direct submission approval and any pending first one (#554), so
    widening the set again, which one moderator may do for an
    Organizer-owned application, never brings direct authority back
    without two new direct approvals. It closes an open app review too
    (#560). False, recording nothing, for the same set.
    """
    granted = _check_scope_set(scope_set)
    reason = _check_reason(reason)
    account = _check_actor(actor)
    with transaction.atomic():
        locked = _lock(application, account)
        if locked.revoked_at is not None:
            raise ApprovalRefused(REVOKED)
        if locked.is_assistant:
            raise ApprovalRefused(ASSISTANT_NO_SCOPE_SET)
        if locked.approved_at is None:
            raise ApprovalRefused(NOT_APPROVED)
        current = locked.scope_set
        if current == granted:
            return False
        if _apart(current, granted):
            raise ApprovalRefused(SCOPE_SETS_APART)
        if current in GRANTED_SCOPE_SETS and not (
            SCOPE_SETS[granted] < SCOPE_SETS[ScopeSet(current)]
        ):
            raise ApprovalRefused(SCOPE_SET_WIDENS)
        requested_problem = _requested_problem(locked, granted)
        if requested_problem is not None:
            raise ApprovalRefused(requested_problem)
        before = snapshot(locked, _DIRECT_CHANGE_SNAPSHOT_FIELDS)
        locked.scope_set = granted
        _clear_first(locked)
        written = ["scope_set", *_FIRST_FIELDS]
        ends_direct = Scope.MATCHES_WRITE not in SCOPE_SETS[granted]
        if ends_direct:
            _clear_direct(locked)
            written += _DIRECT_SNAPSHOT_FIELDS
        locked.save(update_fields=written)
        if ends_direct:
            close_open_reviews(
                locked,
                actor=account,
                reason=reason,
                rule=ReviewCloseRule.DIRECT_APPROVAL_ENDED,
            )
        record_event(
            action=AuditAction.OAUTH_APP_SCOPE_SET,
            target=locked,
            actor=account,
            before=before,
            after=snapshot(locked, _DIRECT_CHANGE_SNAPSHOT_FIELDS),
            reason=reason,
        )
    _copy(locked, application)
    return True


def approve_linking(
    application: PartnerApplication,
    *,
    actor: "_User | AnonymousUser",
    reason: str,
    reviewed: str | None = None,
) -> ApprovalOutcome:
    """Approve ``application`` for Log in with OPEN (#75), or record a
    platform's first such approval. ``UNCHANGED``, recording nothing, when
    it is already approved for it. See the module docstring."""
    reason = _check_reason(reason)
    account = _check_actor(actor)
    with transaction.atomic():
        locked = _lock(application, account, with_organizer=True)
        _check_reviewed(locked, reviewed)
        if locked.revoked_at is not None:
            raise ApprovalRefused(REVOKED)
        if locked.suspended_at is not None:
            raise ApprovalRefused(SUSPENDED)
        if locked.linking_approved_at is not None:
            return ApprovalOutcome.UNCHANGED
        problem = linking_problem(locked)
        if problem is not None:
            raise ApprovalRefused(problem)
        before = snapshot(locked, _LINKING_SNAPSHOT_FIELDS)
        now = timezone.now()
        if is_platform(locked) and locked.linking_first_approved_at is None:
            locked.linking_first_approved_at = now
            locked.linking_first_approved_by = account
            locked.save(update_fields=_LINKING_FIRST_FIELDS)
            stage = ApprovalStage.FIRST
            outcome = ApprovalOutcome.FIRST_RECORDED
        else:
            if is_platform(locked):
                if locked.linking_first_approved_by_id == account.pk:
                    raise NotAllowedToReview(SAME_MODERATOR)
                first = _reviewer(locked.linking_first_approved_by_id)
                if first is None or _conflicts(locked, first):
                    raise ApprovalRefused(LINKING_FIRST_STALE)
                stage = ApprovalStage.FINAL
            else:
                stage = ApprovalStage.SINGLE
            locked.linking_approved_at = now
            locked.linking_approved_by = account
            _clear_linking_first(locked)
            locked.save(update_fields=_LINKING_SNAPSHOT_FIELDS)
            outcome = ApprovalOutcome.APPROVED
        record_event(
            action=AuditAction.OAUTH_APP_LINKING_APPROVE,
            target=locked,
            actor=account,
            before=before,
            after={
                **snapshot(locked, _LINKING_SNAPSHOT_FIELDS),
                "stage": stage.value,
            },
            reason=reason,
        )
    _copy(locked, application)
    return outcome


def withdraw_linking(
    application: PartnerApplication,
    *,
    actor: "_User | AnonymousUser",
    reason: str,
) -> bool:
    """Withdraw the Log in with OPEN approval and any pending first one.

    When an approval was in force, every token the application holds for
    a player ends in the same transaction (``revoke_player_tokens``);
    client credentials tokens stay. Every player's Link Consent to it is
    deleted (#76). False, recording nothing, when there is nothing to
    clear.
    """
    reason = _check_reason(reason)
    account = _check_actor(actor)
    with transaction.atomic():
        locked = _lock(application, account)
        if (
            locked.linking_approved_at is None
            and locked.linking_first_approved_at is None
        ):
            return False
        before = snapshot(locked, _LINKING_SNAPSHOT_FIELDS)
        was_approved = locked.linking_approved_at is not None
        _clear_linking(locked)
        locked.save(update_fields=_LINKING_SNAPSHOT_FIELDS)
        ended = revoke_player_tokens(locked) if was_approved else 0
        delete_link_consents(locked)
        record_event(
            action=AuditAction.OAUTH_APP_LINKING_WITHDRAW,
            target=locked,
            actor=account,
            before=before,
            after={
                **snapshot(locked, _LINKING_SNAPSHOT_FIELDS),
                "credentials_ended": ended,
            },
            reason=reason,
        )
    _copy(locked, application)
    return True


def approve_direct(
    application: PartnerApplication,
    *,
    actor: "_User | AnonymousUser",
    reason: str,
    reviewed: str | None = None,
) -> ApprovalOutcome:
    """Approve ``application`` for direct submission (#554, ADR 0128), or
    record the first of its two approvals. ``UNCHANGED``, recording
    nothing, when it is already approved for it. Two different moderators
    for every application, platform or Organizer-owned. See the module
    docstring."""
    reason = _check_reason(reason)
    account = _check_actor(actor)
    with transaction.atomic():
        locked = _lock(application, account, with_organizer=True)
        _check_reviewed(locked, reviewed)
        if locked.revoked_at is not None:
            raise ApprovalRefused(REVOKED)
        if locked.suspended_at is not None:
            raise ApprovalRefused(SUSPENDED)
        if locked.direct_approved_at is not None:
            return ApprovalOutcome.UNCHANGED
        problem = direct_problem(locked)
        if problem is not None:
            raise ApprovalRefused(problem)
        before = snapshot(locked, _DIRECT_SNAPSHOT_FIELDS)
        now = timezone.now()
        if locked.direct_first_approved_at is None:
            locked.direct_first_approved_at = now
            locked.direct_first_approved_by = account
            locked.save(update_fields=_DIRECT_FIRST_FIELDS)
            stage = ApprovalStage.FIRST
            outcome = ApprovalOutcome.FIRST_RECORDED
        else:
            if locked.direct_first_approved_by_id == account.pk:
                raise NotAllowedToReview(DIRECT_SAME_MODERATOR)
            if not direct_first_counts(locked):
                raise ApprovalRefused(DIRECT_FIRST_STALE)
            locked.direct_approved_at = now
            locked.direct_approved_by = account
            _clear_direct_first(locked)
            locked.save(update_fields=_DIRECT_SNAPSHOT_FIELDS)
            stage = ApprovalStage.FINAL
            outcome = ApprovalOutcome.APPROVED
        record_event(
            action=AuditAction.OAUTH_APP_DIRECT_APPROVE,
            target=locked,
            actor=account,
            before=before,
            after={
                **snapshot(locked, _DIRECT_SNAPSHOT_FIELDS),
                "stage": stage.value,
            },
            reason=reason,
        )
    _copy(locked, application)
    return outcome


def withdraw_direct(
    application: PartnerApplication,
    *,
    actor: "_User | AnonymousUser",
    reason: str,
) -> bool:
    """Withdraw the direct submission approval and any pending first one
    (#554). How a moderator refuses a pending first approval, and how
    moderators take direct authority away without suspending the
    application.

    Ends no token: client credentials tokens stay, and direct authority is
    read on every request. Closes an open app review (#560). Allowed on a
    suspended application; refused on a revoked one, which can never be
    changed again. False, recording nothing, when there is nothing to
    clear.
    """
    reason = _check_reason(reason)
    account = _check_actor(actor)
    with transaction.atomic():
        locked = _lock(application, account)
        if locked.revoked_at is not None:
            raise ApprovalRefused(REVOKED)
        if (
            locked.direct_approved_at is None
            and locked.direct_first_approved_at is None
        ):
            return False
        before = snapshot(locked, _DIRECT_SNAPSHOT_FIELDS)
        _clear_direct(locked)
        locked.save(update_fields=_DIRECT_SNAPSHOT_FIELDS)
        close_open_reviews(
            locked,
            actor=account,
            reason=reason,
            rule=ReviewCloseRule.DIRECT_APPROVAL_ENDED,
        )
        record_event(
            action=AuditAction.OAUTH_APP_DIRECT_WITHDRAW,
            target=locked,
            actor=account,
            before=before,
            after=snapshot(locked, _DIRECT_SNAPSHOT_FIELDS),
            reason=reason,
        )
    _copy(locked, application)
    return True


def clear_application_review(
    review: ApplicationReview,
    *,
    actor: "_User | AnonymousUser",
    reason: str,
) -> bool:
    """Clear an open app review (#560) as a moderator: it was looked at.

    Changes only the review. The same flags do not open it again. Allowed
    while the application is suspended. False, recording nothing, when it
    is already closed.
    """
    reason = _check_reason(reason)
    account = _check_actor(actor)
    with transaction.atomic():
        _lock(review.application, account)
        locked = ApplicationReview.objects.select_for_update().get(pk=review.pk)
        if locked.closed_at is not None:
            return False
        close_review(
            locked, actor=account, reason=reason, rule=ReviewCloseRule.MODERATOR
        )
    review.closed_at = locked.closed_at
    review.close_rule = locked.close_rule
    return True


def clear_pending_first_approval(locked: PartnerApplication) -> bool:
    """Clear a platform's pending first approval, because the owner raised
    the requested Scope Set and the review starts again (#430). True when
    one was pending.

    Call only inside the caller's transaction, under the application's
    row lock (``apps.partners.registration`` holds it). Only this module
    writes the review fields; the caller records the Audit Event.
    """
    if locked.first_approved_at is None:
        return False
    _clear_first(locked)
    locked.save(update_fields=_FIRST_FIELDS)
    return True


def revoke_tokens(application: PartnerApplication) -> int:
    """End every token of ``application`` and return how many.

    Call only inside the caller's transaction, under the application's
    row lock. Refresh tokens are marked revoked and kept (reuse
    detection, as ``clear_expired`` expects); access tokens, grants, ID
    tokens, and device grants are deleted. Revoked first, then deleted,
    so a refresh token never outlives its revocation.
    """
    return _end_tokens(application, players_only=False)


def delete_link_consents(application: PartnerApplication) -> None:
    """Delete every player's remembered Link Consent to ``application``
    (#76, ADR 0116), so the next request asks again.

    Call only inside the caller's transaction, under the application's
    row lock: the approval of a Link Request holds the application
    ``FOR SHARE`` before it reads or writes a consent, so it waits.
    """
    LinkConsent.objects.filter(application_id=application.pk).delete()


def revoke_player_tokens(application: PartnerApplication) -> int:
    """End every token ``application`` holds for a player (a token with an
    Account: Log in with OPEN, #75) and return how many.

    As ``revoke_tokens``, but client credentials tokens, which have no
    Account, stay. Call only inside the caller's transaction, under the
    application's row lock.
    """
    return _end_tokens(application, players_only=True)


def revoke_account_tokens(application: PartnerApplication, account_id: Any) -> int:
    """End every token ``application`` holds for one Account (a player
    removing a linked app, #77, ADR 0117) and return how many.

    As ``revoke_tokens``, but only the Account's tokens, grants, ID
    tokens, and device grants; other players' and the application's
    client credentials tokens stay. Call only inside the caller's
    transaction, under the removal's locks (the Account ``FOR UPDATE``,
    then the application ``FOR KEY SHARE``; see
    ``apps.partners.linked_apps``).
    """
    return _end_tokens(application, players_only=True, account_id=account_id)


def _end_tokens(
    application: PartnerApplication,
    *,
    players_only: bool,
    account_id: Any = None,
) -> int:
    refresh_model = get_refresh_token_model()
    now = timezone.now()
    owned: dict[str, Any] = {"application_id": application.pk}
    if players_only:
        owned["user__isnull"] = False
    if account_id is not None:
        owned["user_id"] = account_id
    live = refresh_model.objects.filter(**owned, revoked__isnull=True)
    try:
        with transaction.atomic():
            ended = live.update(revoked=now, updated=now)
    except IntegrityError:
        # Uniqueness is (token_checksum, revoked): two live rows with one
        # checksum cannot share a timestamp. Give each its own.
        ended = 0
        for token in live.order_by("pk"):
            token.revoked = timezone.now()
            token.updated = token.revoked
            token.save(update_fields=["revoked", "updated"])
            ended += 1
    access_model = get_access_token_model()
    _, deleted = access_model.objects.filter(**owned).delete()
    # Not the API tokens deleted with them (#945): expired ones stay until the
    # daily cleanup, so they would tell how often an assistant was used.
    ended += deleted.get(access_model._meta.label, 0)
    ended += get_id_token_model().objects.filter(**owned).delete()[0]
    ended += get_grant_model().objects.filter(**owned).delete()[0]
    devices = get_device_grant_model().objects.filter(client_id=application.client_id)
    if players_only:
        devices = devices.filter(user__isnull=False)
    if account_id is not None:
        devices = devices.filter(user_id=account_id)
    ended += devices.delete()[0]
    return int(ended)


def _approval_problem(
    application: PartnerApplication,
    scope_set: str,
    *,
    suspended_ok: bool,
    needs_request: bool,
) -> str | None:
    if application.revoked_at is not None:
        return REVOKED
    if application.suspended_at is not None and not suspended_ok:
        return SUSPENDED
    set_problem = _scope_set_problem(application, scope_set)
    if set_problem is not None:
        return set_problem
    if needs_request and application.production_requested_at is None:
        return NO_REQUEST
    if application.organizer_id is not None and not _organizer_verified(
        application.organizer_id
    ):
        return ORGANIZER_NOT_VERIFIED
    if not all(_is_https(uri) for uri in application.redirect_uris.split()):
        return REDIRECT_NOT_HTTPS
    if not application.security_contact_email:
        return NO_SECURITY_CONTACT
    if application.sharing_rules_accepted_at is None:
        return NO_SHARING_RULES
    if not _owner_ok(application):
        return OWNER_PROBLEM
    if application.organizer_id is not None and not _owner_is_admin(application):
        return OWNER_NOT_ORGANIZER_ADMIN
    return None


def _scope_set_problem(application: PartnerApplication, scope_set: str) -> str | None:
    """Why ``application`` may not be approved with ``scope_set``, whatever
    its other fields hold: an AI assistant (#942) is a public client and
    names none, and any other application names a set within the one it
    requested."""
    if application.is_assistant:
        if scope_set != ScopeSet.NONE:
            return ASSISTANT_NO_SCOPE_SET
        if application.client_type != PartnerApplication.CLIENT_PUBLIC:
            return ASSISTANT_NOT_PUBLIC
        return None
    if application.requested_scope_set not in GRANTED_SCOPE_SETS:
        return NOT_REQUESTED
    if scope_set not in GRANTED_SCOPE_SETS:
        return SCOPE_SET_MESSAGE
    return _requested_problem(application, ScopeSet(scope_set))


def _organizer_verified(organizer_id: int) -> bool:
    return Organizer.objects.filter(pk=organizer_id, verified_at__isnull=False).exists()


def _owner_is_admin(application: PartnerApplication) -> bool:
    """The owner still administers the owning Organizer (#430): admin
    role, active, MFA, no New Member Hold."""
    return (
        application.user_id is not None
        and application.organizer_id is not None
        and _is_admin(application.user_id, application.organizer_id)
    )


def _organizer_problem(application: PartnerApplication) -> str | None:
    """For an Organizer-owned application, a verified Organizer that the
    owner still administers. None for a platform."""
    if application.organizer_id is None:
        return None
    if not _organizer_verified(application.organizer_id):
        return ORGANIZER_NOT_VERIFIED
    if not _owner_is_admin(application):
        return OWNER_NOT_ORGANIZER_ADMIN
    return None


def _granted_scopes(scope_set: str) -> frozenset[Scope]:
    """The scopes of a stored Scope Set, none for an empty or unknown one."""
    try:
        return SCOPE_SETS.get(ScopeSet(scope_set), frozenset())
    except ValueError:
        return frozenset()


def _apart(current: str, named: ScopeSet) -> bool:
    """Neither the held set nor the named one holds the other (read only
    and results only, #678), so moving between them would gain a scope:
    neither approval nor set Scope Set does it. False for an empty set."""
    if current not in GRANTED_SCOPE_SETS:
        return False
    held, wanted = SCOPE_SETS[ScopeSet(current)], SCOPE_SETS[named]
    return not held <= wanted and not wanted <= held


def _requested_problem(
    application: PartnerApplication, granted: ScopeSet
) -> str | None:
    """The requested set must be set and hold every scope of ``granted``."""
    requested = application.requested_scope_set
    if requested not in GRANTED_SCOPE_SETS:
        return NOT_REQUESTED
    if not SCOPE_SETS[granted] <= SCOPE_SETS[ScopeSet(requested)]:
        return WIDER_THAN_REQUESTED
    return None


def _is_https(uri: str) -> bool:
    try:
        parts = urlsplit(uri)
    except ValueError:
        return False
    return parts.scheme.lower() == "https" and bool(parts.netloc)


def _owner_ok(application: PartnerApplication) -> bool:
    if application.user_id is None:
        return False
    owner = get_user_model().objects.filter(pk=application.user_id).first()
    return owner is not None and owner.is_active and has_mfa(owner)


def _check_reason(reason: object) -> str:
    text = reason.strip() if isinstance(reason, str) else ""
    if not text or len(text) > REASON_MAX_LENGTH:
        raise ValueError(REASON_MESSAGE)
    return text


def _check_scope_set(scope_set: object) -> ScopeSet:
    if not isinstance(scope_set, str) or scope_set not in GRANTED_SCOPE_SETS:
        raise ValueError(SCOPE_SET_MESSAGE)
    return ScopeSet(scope_set)


def may_review_application(
    account: "_User | AnonymousUser", application: PartnerApplication
) -> bool:
    """Whether ``account`` may act on ``application`` as a moderator, by the
    rules of every call here. Reads only and takes no lock, so it is for
    telling people (#977), never in place of a call's own check."""
    fresh = _reviewer(account.pk)
    return fresh is not None and not _conflicts(application, fresh)


def _check_actor(actor: "_User | AnonymousUser") -> "_User":
    """The actor, loaded again, when it may review; else NotAllowedToReview.

    Neither a stale ``is_active`` nor a cached permission set counts.
    """
    if not getattr(actor, "is_authenticated", False) or actor.pk is None:
        raise NotAllowedToReview(NOT_ALLOWED)
    fresh = _reviewer(actor.pk)
    if fresh is None:
        raise NotAllowedToReview(NOT_ALLOWED)
    return fresh


def _reviewer(pk: Any) -> "_User | None":
    """The Account ``pk``, loaded again, when it is active with the review
    permission and MFA; else None."""
    fresh = get_user_model().objects.filter(pk=pk).first()
    if (
        fresh is None
        or not fresh.is_active
        or not fresh.has_perm(REVIEW_PERMISSION)
        or not has_mfa(fresh)
    ):
        return None
    return fresh


def _first_still_counts(locked: PartnerApplication) -> bool:
    """Whether the pending first approval's moderator still may review it:
    active, with the permission and MFA, and not now its owner or a member
    of its owning Organizer. Under the application lock."""
    first = _reviewer(locked.first_approved_by_id)
    return first is not None and not _conflicts(locked, first)


def _conflicts(locked: PartnerApplication, account: "_User") -> bool:
    """Whether ``account`` owns ``locked`` or is a member, in any role, of
    its owning Organizer."""
    if locked.user_id == account.pk:
        return True
    return (
        locked.organizer_id is not None
        and OrganizerMember.objects.filter(
            organizer_id=locked.organizer_id, account_id=account.pk
        ).exists()
    )


def _lock(
    application: PartnerApplication,
    account: "_User",
    *,
    with_organizer: bool = False,
) -> PartnerApplication:
    """Lock the row and refuse the owner and the owning Organizer's members.

    Under the lock, so concurrent calls run in turn and the second sees
    the first's writes (a platform's two approvals included).

    ``with_organizer`` (approve, unsuspend, ``approve_linking``, and
    ``approve_direct``, which check the owner's admin membership and the
    Organizer's verification, #430) first locks
    the owning Organizer ``FOR NO KEY UPDATE``, before the application:
    the order Account deletion, member removal and role changes, verify,
    unverify, registration, and the production request take (Organizer,
    then application, or the Organizer alone), so none can deadlock with
    it. It conflicts with the ``FOR UPDATE`` those changes take, so the
    checks see what they committed. The Organizer is read from the
    application before its lock; a change to it meanwhile is refused.
    """
    organizer_id = None
    if with_organizer:
        organizer_id = (
            PartnerApplication.objects.filter(pk=application.pk)
            .values_list("organizer_id", flat=True)
            .first()
        )
        if organizer_id is not None:
            list(
                Organizer.objects.select_for_update(no_key=True)
                .filter(pk=organizer_id)
                .values_list("pk", flat=True)
            )
    locked = PartnerApplication.objects.select_for_update().get(pk=application.pk)
    if with_organizer and locked.organizer_id != organizer_id:
        raise ApprovalRefused(ORGANIZER_CHANGED)
    if _conflicts(locked, account):
        raise NotAllowedToReview(CONFLICT)
    return locked


def _clear_linking_first(locked: PartnerApplication) -> None:
    locked.linking_first_approved_at = None
    locked.linking_first_approved_by = None


def _clear_linking(locked: PartnerApplication) -> None:
    locked.linking_approved_at = None
    locked.linking_approved_by = None
    _clear_linking_first(locked)


def _clear_direct_first(locked: PartnerApplication) -> None:
    locked.direct_first_approved_at = None
    locked.direct_first_approved_by = None


def _clear_direct(locked: PartnerApplication) -> None:
    locked.direct_approved_at = None
    locked.direct_approved_by = None
    # The trial belongs to the approval (#557): the next one starts again.
    locked.direct_trial_ended_at = None
    _clear_direct_first(locked)


def _clear_first(locked: PartnerApplication) -> None:
    locked.first_approved_at = None
    locked.first_approved_by = None
    locked.first_approved_scope_set = ScopeSet.NONE


def _record(
    action: AuditAction,
    locked: PartnerApplication,
    account: "_User",
    before: dict[str, Any],
    reason: str,
    **extra: Any,
) -> None:
    record_event(
        action=action,
        target=locked,
        actor=account,
        before=before,
        after={**snapshot(locked, _SNAPSHOT_FIELDS), **extra},
        reason=reason,
    )


def _copy(locked: PartnerApplication, application: PartnerApplication) -> None:
    """Give the caller's instance the stored review state."""
    for field in PartnerApplication._meta.concrete_fields:
        if field.name in _COPIED_FIELDS:
            setattr(application, field.attname, getattr(locked, field.attname))
