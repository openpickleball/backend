"""Moderator review of Partner Applications (issue #29, ADR 0064).

Approval decides whether an application may get production tokens, so it
is security-sensitive (CLAUDE.md, hard rule 8). These are the only ways
to write the review fields (``REVIEW_FIELDS``): approve, reject, suspend,
unsuspend, revoke, and set the Scope Set.

Every call takes a reason (1 to ``REASON_MAX_LENGTH`` characters) and an
actor that is an active Account with ``partners.review_partnerapplication``
and MFA (``apps.accounts.mfa.has_mfa``), read again from the database.
Under the application's row lock, the actor must not be the application's
owner (``user``) or a member, in any role, of its owning Organizer.
Otherwise ``NotAllowedToReview``, and nothing is written. A call that
breaks a state rule raises ``ApprovalRefused`` with fixed text naming
what is missing, and writes nothing. Every message is fixed text that
never repeats an input.

Each call records at most one Audit Event in the same transaction, none
when it changes nothing, with ``before`` and ``after`` from ``snapshot``
of the review fields, ``is_sandbox``, and ``production_requested_at``
(never the name, purpose,
contact address, or secret), and the reason.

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
application keeps its current set meanwhile. The sandbox check (#74) is not a condition yet.

Suspension can be undone; revocation is permanent. Both end every token
of the application at once (``revoke_tokens``), and ``is_approved`` turns
false, so ``PartnerAuth``, the token endpoint, and
``apps.matches.permissions`` refuse it.
"""

from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.utils import timezone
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
from apps.clubs.self_service import _is_admin
from apps.partners.emails import send_approval_email
from apps.partners.models import (
    REQUEST_FIELDS,
    REVIEW_PERMISSION,
    PartnerApplication,
)
from apps.partners.scopes import SCOPE_SETS, ScopeSet

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser, _User

__all__ = [
    "NO_REQUEST",
    "OWNER_NOT_ORGANIZER_ADMIN",
    "REVIEW_PERMISSION",
    "ApprovalOutcome",
    "ApprovalRefused",
    "ApprovalStage",
    "NotAllowedToReview",
    "approval_problem",
    "approve_application",
    "clear_pending_first_approval",
    "is_platform",
    "reject_application",
    "revoke_application",
    "revoke_tokens",
    "set_scope_set",
    "suspend_application",
    "unsuspend_application",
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
_FIRST_FIELDS = ["first_approved_at", "first_approved_by", "first_approved_scope_set"]
_APPROVE_FIELDS = ["approved_at", "approved_by", "scope_set", "is_sandbox"]
_GRANTED = (ScopeSet.READ_ONLY, ScopeSet.SUBMITTER)

# Fixed texts, never a submitted value.
REASON_MESSAGE = f"Give a reason of at most {REASON_MAX_LENGTH} characters."
SCOPE_SET_MESSAGE = "Choose a Scope Set: read only or submitter."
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
WIDER_THAN_REQUESTED = "The Scope Set is wider than the one the application requested."
ORGANIZER_NOT_VERIFIED = "The owning organizer is not verified."
REDIRECT_NOT_HTTPS = "Every redirect URI must use https."
NO_SECURITY_CONTACT = "The application has no security contact address."
NO_SHARING_RULES = "The partner has not accepted the sharing rules."
OWNER_NOT_ORGANIZER_ADMIN = (
    "The owner account is no longer an admin of the owning organizer."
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


def is_platform(application: PartnerApplication) -> bool:
    """True for an application with no owning Organizer (ADR 0064)."""
    return application.organizer_id is None


def approval_problem(application: PartnerApplication, scope_set: str) -> str | None:
    """Why ``application`` may not be approved with ``scope_set`` now, as
    fixed text, or None. Every approval rule but the actor's. Reads only.
    """
    return _approval_problem(
        application, scope_set, suspended_ok=False, needs_request=True
    )


def approve_application(
    application: PartnerApplication,
    *,
    actor: "_User | AnonymousUser",
    scope_set: str,
    reason: str,
) -> ApprovalOutcome:
    """Approve ``application`` with ``scope_set``, or record a platform's
    first approval. See the module docstring for the rules."""
    granted = _check_scope_set(scope_set)
    reason = _check_reason(reason)
    account = _check_actor(actor)
    with transaction.atomic():
        locked = _lock(application, account, with_organizer=True)
        if locked.revoked_at is not None:
            raise ApprovalRefused(REVOKED)
        if locked.suspended_at is not None:
            raise ApprovalRefused(SUSPENDED)
        if locked.approved_at is not None:
            current = locked.scope_set
            if current == granted:
                return ApprovalOutcome.UNCHANGED
            if current in _GRANTED and not (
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

    The owner may ask again. Refused for a revoked application, and for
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
        _record(AuditAction.OAUTH_APP_REJECT, locked, account, before, reason)
    _copy(locked, application)
    return True


def suspend_application(
    application: PartnerApplication,
    *,
    actor: "_User | AnonymousUser",
    reason: str,
) -> bool:
    """Suspend an approved application: end every token, block new ones,
    and clear any pending first approval. False, recording nothing, when
    it is already suspended."""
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
        before = snapshot(locked, _SNAPSHOT_FIELDS)
        locked.suspended_at = timezone.now()
        _clear_first(locked)
        locked.save(update_fields=["suspended_at", *_FIRST_FIELDS])
        ended = revoke_tokens(locked)
        _record(
            AuditAction.OAUTH_APP_SUSPEND,
            locked,
            account,
            before,
            reason,
            credentials_ended=ended,
        )
    _copy(locked, application)
    return True


def unsuspend_application(
    application: PartnerApplication,
    *,
    actor: "_User | AnonymousUser",
    reason: str,
) -> bool:
    """Lift a suspension, once the application meets the approval rules for
    its current Scope Set. One moderator, a platform too. Ends every token
    again first, so a token stored by a request that raced the suspension
    never works. False, recording nothing, when it is not suspended."""
    reason = _check_reason(reason)
    account = _check_actor(actor)
    with transaction.atomic():
        locked = _lock(application, account, with_organizer=True)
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
    first approval, suspension, and an open production access request,
    and end every token. False, recording
    nothing, when it is already revoked."""
    reason = _check_reason(reason)
    account = _check_actor(actor)
    with transaction.atomic():
        locked = _lock(application, account)
        if locked.revoked_at is not None:
            return False
        before = snapshot(locked, _SNAPSHOT_FIELDS)
        locked.revoked_at = timezone.now()
        locked.approved_at = None
        locked.approved_by = None
        locked.scope_set = ScopeSet.NONE
        locked.suspended_at = None
        locked.production_requested_at = None
        _clear_first(locked)
        locked.save(
            update_fields=[
                "revoked_at",
                "approved_at",
                "approved_by",
                "scope_set",
                "suspended_at",
                *_FIRST_FIELDS,
                *REQUEST_FIELDS,
            ]
        )
        ended = revoke_tokens(locked)
        _record(
            AuditAction.OAUTH_APP_REVOKE,
            locked,
            account,
            before,
            reason,
            credentials_ended=ended,
        )
    _copy(locked, application)
    return True


def set_scope_set(
    application: PartnerApplication,
    *,
    actor: "_User | AnonymousUser",
    scope_set: str,
    reason: str,
) -> bool:
    """Narrow an approved application's Scope Set, or fill an empty one
    (an application approved before #28), within its requested set.

    Never widens a non-empty set: that is approval. Clears any pending
    first approval. False, recording nothing, for the same set.
    """
    granted = _check_scope_set(scope_set)
    reason = _check_reason(reason)
    account = _check_actor(actor)
    with transaction.atomic():
        locked = _lock(application, account)
        if locked.revoked_at is not None:
            raise ApprovalRefused(REVOKED)
        if locked.approved_at is None:
            raise ApprovalRefused(NOT_APPROVED)
        current = locked.scope_set
        if current == granted:
            return False
        if current in _GRANTED and not (
            SCOPE_SETS[granted] < SCOPE_SETS[ScopeSet(current)]
        ):
            raise ApprovalRefused(SCOPE_SET_WIDENS)
        requested_problem = _requested_problem(locked, granted)
        if requested_problem is not None:
            raise ApprovalRefused(requested_problem)
        before = snapshot(locked, _SNAPSHOT_FIELDS)
        locked.scope_set = granted
        _clear_first(locked)
        locked.save(update_fields=["scope_set", *_FIRST_FIELDS])
        _record(AuditAction.OAUTH_APP_SCOPE_SET, locked, account, before, reason)
    _copy(locked, application)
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
    refresh_model = get_refresh_token_model()
    now = timezone.now()
    live = refresh_model.objects.filter(
        application_id=application.pk, revoked__isnull=True
    )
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
    ended += (
        get_access_token_model()
        .objects.filter(application_id=application.pk)
        .delete()[0]
    )
    ended += (
        get_id_token_model().objects.filter(application_id=application.pk).delete()[0]
    )
    ended += get_grant_model().objects.filter(application_id=application.pk).delete()[0]
    ended += (
        get_device_grant_model()
        .objects.filter(client_id=application.client_id)
        .delete()[0]
    )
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
    if application.requested_scope_set not in _GRANTED:
        return NOT_REQUESTED
    if scope_set not in _GRANTED:
        return SCOPE_SET_MESSAGE
    requested_problem = _requested_problem(application, ScopeSet(scope_set))
    if requested_problem is not None:
        return requested_problem
    if needs_request and application.production_requested_at is None:
        return NO_REQUEST
    if (
        application.organizer_id is not None
        and not Organizer.objects.filter(
            pk=application.organizer_id, verified_at__isnull=False
        ).exists()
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
    if application.organizer_id is not None and (
        application.user_id is None
        or not _is_admin(application.user_id, application.organizer_id)
    ):
        # The owner still administers its owning Organizer (#430): admin
        # role, active, MFA, no New Member Hold.
        return OWNER_NOT_ORGANIZER_ADMIN
    return None


def _requested_problem(
    application: PartnerApplication, granted: ScopeSet
) -> str | None:
    """The requested set must be set and hold every scope of ``granted``."""
    requested = application.requested_scope_set
    if requested not in _GRANTED:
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
    if not isinstance(scope_set, str) or scope_set not in _GRANTED:
        raise ValueError(SCOPE_SET_MESSAGE)
    return ScopeSet(scope_set)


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

    ``with_organizer`` (approve and unsuspend, which check the owner's
    admin membership and the Organizer's verification, #430) first locks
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
        if field.name in _SNAPSHOT_FIELDS:
            setattr(application, field.attname, getattr(locked, field.attname))
