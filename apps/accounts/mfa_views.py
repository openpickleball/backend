"""allauth's headless MFA views, with OPEN's rules (issue #99, ADR 0043).

OPEN subclasses the allauth views that use or change an Account's
authenticators and serves them at allauth's paths, for both clients
(``headless_urlpatterns()``): TOTP, recovery codes, the MFA login stage,
MFA reauthentication, and, for passkeys (#117, ADR 0056), the
authenticator list, the passkey view, the passkey login stage and
reauthentication, and passkey login.

Audit. Each MFA change records one ``mfa.change`` Audit Event in the
change's own transaction (``apps.accounts.mfa.record_mfa_change``), so
the change and its event commit together or not at all. allauth's own
signals for adding TOTP and making codes run after the commit, which is too
late. Each change also sends ``sign_in_method_changed`` in that transaction
(``apps.accounts.sign_in_methods``, #976): this module reports adding TOTP
and making new codes, and allauth's signals, sent inside the transaction,
report an added passkey and every removal.

- ``ManageTOTPView``: adding TOTP records ``added totp``, and
  ``added recovery_codes`` when the first method made the codes.
  Removing it records ``removed totp``, and ``removed recovery_codes``
  when no other method keeps them.
- ``ManageRecoveryCodesView``: making new codes records
  ``regenerated recovery_codes``.
- ``AuthenticateView`` and ``ReauthenticateView``: a recovery code used
  to log in or to reauthenticate records ``used recovery_codes``.
- ``ManageWebAuthnView``: adding a passkey records ``added webauthn``,
  and ``added recovery_codes`` when the first method made the codes.
  Removing records ``removed webauthn`` once per passkey, and
  ``removed recovery_codes`` when no other method keeps them. A rename,
  a passkey login, and a passkey reauthentication record nothing.

Lock order. Every view's ``dispatch`` runs in ``transaction.atomic()``
and first locks the Account row ``FOR UPDATE`` (the signed-in Account,
or for the login stage the pending login's Account), before the input is
validated or any authenticator is read. allauth then takes the recovery
codes row ``FOR UPDATE`` when it checks a code, and a regeneration locks
the Account row again (already held). So one Account's MFA changes run in
turn, always Account row first: a second removal reads the authenticators
again under the lock and records nothing, and a recovery code login
cannot deadlock with a regeneration. The lock stays ``FOR UPDATE``, because
accepting an invite waits on it through ``hold_active_account`` before it
reads the sender's methods. So a path that deletes session rows and then
needs the Account, as an Audit Event about it does at commit, takes the
Account first (#833).

Sessions. For an Account that has MFA, the management views (TOTP add
and remove, recovery codes view and regenerate, every passkey change)
need a session that
passed the second factor (``session_passed_mfa``: an MFA login, an MFA
reauthentication, or this enrollment). Any other session, such as a
password-only session made before the Account enrolled, gets allauth's
401 listing only the MFA reauthentication flow; a password
reauthentication does not satisfy it, a code reauthentication
(``auth/2fa/reauthenticate``) does. Changing the methods of an Account
that has MFA (adding TOTP or a passkey, the passkey creation options
included, removing either, and making new recovery codes) needs more: the
session's latest reauthentication within ACCOUNT_REAUTHENTICATION_TIMEOUT
must be a second factor step (``reauthenticated_with_mfa``, #464, ADR
0105), so the password cannot add a factor or turn MFA off and then change
the login email. Unseen recovery codes older than that timeout need a TOTP or
passkey reauthentication too (``_may_see_unseen_codes``). With
``ADMIN_REQUIRE_PASSKEY`` on, a staff or superuser Account that has a passkey
needs that step to be a passkey one to add or remove a passkey, the creation
options included (``needs_passkey_step``, #979, ADR 0158): a code is no
longer enough, and the 401 offers only the passkey. A first method keeps allauth's recent reauthentication of
any kind. Adding
TOTP records an ``mfa`` authentication record for the enrolling session
(no row id, not a reauthentication, so allauth's recent reauthentication
rule is unaffected), so that session keeps its access.

Limits (#976, ``over_change_limit``). Each change sends the player an email,
so adding a method and making new codes have an hourly limit for the
Account. Those and every removal also have one for the session, shared with a
provider disconnect, so another session can never use up the player's
removals. A change is counted once every check has let the request through
and before anything is written, so a refused request does not count. Over a
limit the answer is allauth's 429, and nothing changes, is recorded, or is
sent.

Ended sessions (#859, ADR 0047). A signed-in request may wait for the
Account lock while another request ends its session, changes the password,
or deactivates the Account. Under the lock the view reads the session and
the Account again (``apps.accounts.sessions.signed_in_account``). A request
no longer signed in gets allauth's 401 before its input is read, whatever
its method, so no code is used up and nothing changes or is recorded, and
the session cookie is left alone (``apps.accounts.ended_session``).

Waiting logins (#801, ADR 0047). A login that waits at the MFA stage ends
when the Account's password changed after it began, by a reset, a
signed-in change, or the admin, or when the Account is gone. Under the
Account lock, both login stage views compare the session auth hash the
stage noted (``apps/accounts/stages.py``) with the Account's own. A login
that does not match is cleared before the input is read, so no code is
used up and nothing is recorded, and the answer is allauth's 401 for no
waiting login.

Order of checks, a deliberate departure from allauth: for TOTP add and
remove and for regenerating codes, the reauthentication requirement is
checked before allauth validates the input, so a code is never tested
for a session that may not act; such a session gets allauth's 401 with
its flows whatever the code.

Row ids. allauth records an MFA step with the Authenticator's row id and
returns the records in every authenticated response. OPEN's login stage,
reauthentication, and passkey login remove that id from the session's
records before answering (nothing in allauth reads it). allauth's
passkey payload names a passkey by its row id: OPEN's answers name it by
``public_passkey_id`` instead, and rename and remove accept only those
ids, refusing any other with one fixed message
(``apps/accounts/passkeys.py``).

Passkeys. Every input that carries a WebAuthn credential (add, the login
stage, reauthentication, passkey login) refuses one whose origin is not
exactly in ``WEBAUTHN_ALLOWED_ORIGINS`` with allauth's ``incorrect_code``,
before allauth verifies it. All but add also accept the admin's origin,
``ADMIN_WEBAUTHN_ORIGIN``, for an active staff Account only (#466, ADR
0158). An Account with ``is_staff`` or ``is_superuser`` needs user
verification on each of them: the options ask for it as required, and an
answer without it is refused the same way. The passkey view needs the
session rule and a recent reauthentication on every method, its creation
options included. Passkey login finds the Account by the credential id
and locks its row before allauth's login, which keeps every login rule.

A removal that succeeds ends the Account's other sessions (#100, ADR
0047): those with a user session row, in the removal's transaction.

A TOTP or passkey removal that would leave the Account with no method
is refused with 409 ``last_mfa_admin`` (allauth's error shape, fixed text) when the
Account is an admin of an Organizer with no other active admin with MFA
(#232, ADR 0057). It removes and records nothing. The check runs after
the reauthentication requirement, and locks those Organizers
``FOR NO KEY UPDATE`` after the Account row. Clubs get no such block.

A removal records its events first, in a savepoint, so a refusal raised
inside it rolls the events back before allauth answers. A refused or
wrong code writes nothing. Otherwise the responses, status codes, and
errors are allauth's own: each view calls allauth's flows and returns
allauth's response classes.
"""

from datetime import timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, ClassVar, cast

from allauth.account import app_settings as account_settings
from allauth.account.authentication import AUTHENTICATION_METHODS_SESSION_KEY
from allauth.account.internal.flows.login import record_authentication
from allauth.account.internal.flows.logout import logout
from allauth.account.internal.flows.reauthentication import (
    raise_if_reauthentication_required,
)
from allauth.account.internal.stagekit import clear_login
from allauth.account.models import Login
from allauth.account.stages import LoginStageController
from allauth.headless.base.response import (
    APIResponse,
    AuthenticationResponse,
    ReauthenticationResponse,
)
from allauth.headless.mfa import response as mfa_response
from allauth.headless.mfa.views import AuthenticateView as BaseAuthenticateView
from allauth.headless.mfa.views import (
    AuthenticateWebAuthnView as BaseAuthenticateWebAuthnView,
)
from allauth.headless.mfa.views import AuthenticatorsView as BaseAuthenticatorsView
from allauth.headless.mfa.views import LoginWebAuthnView as BaseLoginWebAuthnView
from allauth.headless.mfa.views import (
    ManageRecoveryCodesView as BaseManageRecoveryCodesView,
)
from allauth.headless.mfa.views import ManageTOTPView as BaseManageTOTPView
from allauth.headless.mfa.views import (
    ManageWebAuthnView as BaseManageWebAuthnView,
)
from allauth.headless.mfa.views import ReauthenticateView as BaseReauthenticateView
from allauth.headless.mfa.views import (
    ReauthenticateWebAuthnView as BaseReauthenticateWebAuthnView,
)
from allauth.mfa.adapter import get_adapter as get_mfa_adapter
from allauth.mfa.models import Authenticator
from allauth.mfa.totp.internal import flows as totp_flows
from allauth.mfa.webauthn.internal import flows as webauthn_flows
from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.utils.decorators import method_decorator

from apps.accounts.ended_session import ended_session_answer
from apps.accounts.lockout import CountsFailures, LockoutAnswers429
from apps.accounts.mfa import (
    MFA_METHOD_TYPES,
    accounts_with_mfa,
    has_mfa,
    needs_passkey_step,
    reauthenticated_with_mfa,
    record_mfa_change,
    session_passed_mfa,
)
from apps.accounts.passkeys import (
    AddPasskeyInput,
    AuthenticatePasskeyInput,
    DeletePasskeyInput,
    LoginPasskeyInput,
    ReauthenticatePasskeyInput,
    UpdatePasskeyInput,
    creation_options,
    origin_allowed_for,
    public_passkey_id,
    request_options,
)
from apps.accounts.sessions import end_other_sessions, signed_in_account
from apps.accounts.sign_in_methods import (
    SignInMethodChange,
    over_change_limit,
    report_sign_in_change,
)
from apps.accounts.sign_in_notice import one_notice
from apps.accounts.stages import AuthenticateStage
from config.security_counts import Kind

if TYPE_CHECKING:
    from django.contrib.auth.models import _User
    from django.http import HttpRequest, HttpResponse, HttpResponseBase

_PASSKEY: tuple[str, ...] = (Authenticator.Type.WEBAUTHN,)

# allauth's flow id for a reauthentication with an MFA code.
_MFA_REAUTHENTICATE_FLOW = "mfa_reauthenticate"


def _account(user: object) -> "_User":
    """The Account itself, not Django's lazy ``request.user``."""
    return cast("_User", getattr(user, "_wrapped", user))


def _lock_account(pk: int) -> None:
    """Take the Account row ``FOR UPDATE`` (the first lock of every view)."""
    list(
        get_user_model()
        .objects.select_for_update()
        .filter(pk=pk)
        .values_list("pk", flat=True)
    )


LAST_MFA_ADMIN_MESSAGE = (
    "You are the last admin with two-factor authentication of an organizer. "
    "Make another admin, or have one set up two-factor authentication, first."
)


def _check_method_removal(
    account: "_User", removing: list[int]
) -> tuple[bool, "HttpResponse | None"]:
    """Whether removing the Authenticators ``removing`` leaves ``account``
    with no method (TOTP or passkey), and the 409 ``last_mfa_admin``
    refusal when it would while the Account is an admin of an Organizer
    with no other active admin with MFA and no New Member Hold in force
    (#232). Shared by TOTP and passkey removal; call after the
    reauthentication requirement, under the Account lock."""
    last_method = (
        not Authenticator.objects.filter(user_id=account.pk, type__in=MFA_METHOD_TYPES)
        .exclude(pk__in=removing)
        .exists()
    )
    if last_method and _leaves_organizer_without_mfa_admin(account):
        # Nothing removed or recorded.
        return last_method, JsonResponse(
            {
                "status": HTTPStatus.CONFLICT,
                "errors": [
                    {"message": LAST_MFA_ADMIN_MESSAGE, "code": "last_mfa_admin"}
                ],
            },
            status=HTTPStatus.CONFLICT,
        )
    return last_method, None


def schedule_mfa_removed(account_id: int) -> None:
    """``apps.clubs.notices.schedule_mfa_removed``, imported late: the
    clubs app imports this app's modules."""
    from apps.clubs.notices import schedule_mfa_removed as schedule

    schedule(account_id)


def _leaves_organizer_without_mfa_admin(account: "_User") -> bool:
    """Whether ``account`` is an admin of an Organizer with no other active
    admin with MFA and no New Member Hold in force (#232).

    Locks those Organizers ``FOR NO KEY UPDATE``, ordered by id, after the
    Account row the view already holds and before counting, so this runs
    in turn with the self-service changes (which take the Organizer
    ``FOR UPDATE``) and with another admin's removal, without blocking a
    membership insert's ``FOR KEY SHARE``. Never a Club: no Club lock may
    be taken on this path (ADR 0055).
    """
    # Imported here: apps.clubs imports this app's modules.
    from apps.clubs.models import MemberRole, Organizer, OrganizerMember, not_held

    organizer_ids = list(
        Organizer.objects.select_for_update(no_key=True)
        .filter(
            pk__in=OrganizerMember.objects.filter(
                account_id=account.pk, role=MemberRole.ADMIN
            ).values("organizer_id")
        )
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    for organizer_id in organizer_ids:
        others = (
            OrganizerMember.objects.filter(
                # A held admin cannot act, so it does not count.
                not_held(),
                organizer_id=organizer_id,
                role=MemberRole.ADMIN,
                account__is_active=True,
                account_id__in=accounts_with_mfa(),
            )
            .exclude(account_id=account.pk)
            .exists()
        )
        if not others:
            return True
    return False


def _strip_mfa_ids(request: "HttpRequest") -> None:
    """Remove the Authenticator row id from the session's MFA records."""
    records = request.session.get(AUTHENTICATION_METHODS_SESSION_KEY)
    if not isinstance(records, list):
        return
    stripped = [
        {key: value for key, value in record.items() if key != "id"}
        if isinstance(record, dict) and record.get("method") == "mfa"
        else record
        for record in records
    ]
    if stripped != records:
        request.session[AUTHENTICATION_METHODS_SESSION_KEY] = stripped


def _record_if_recovery_code(authenticator: Authenticator) -> None:
    if authenticator.type == Authenticator.Type.RECOVERY_CODES:
        record_mfa_change(
            _account(authenticator.user), "used", Authenticator.Type.RECOVERY_CODES
        )


def _may_see_unseen_codes(request: "HttpRequest", account: "_User") -> bool:
    """Whether the session may see the Account's recovery codes now.

    Codes already seen are never shown again (allauth's
    ``MFA_RECOVERY_CODES_SHOW_ONCE``), so only unseen ones need this. Codes
    made less than ACCOUNT_REAUTHENTICATION_TIMEOUT ago (an enrollment, or
    a regeneration, which makes a new row) keep allauth's reauthentication
    of any kind. Older unseen codes need the session's latest
    reauthentication to be a TOTP or passkey one: a recovery code cannot
    reveal recovery codes, and a password must not (#464, ADR 0105).
    Read under the Account lock.
    """
    codes = Authenticator.objects.filter(
        user_id=account.pk, type=Authenticator.Type.RECOVERY_CODES
    ).first()
    if codes is None or codes.wrap().did_view:
        return True
    window = timedelta(seconds=account_settings.REAUTHENTICATION_TIMEOUT)
    if timezone.now() - codes.created_at < window:
        return True
    return reauthenticated_with_mfa(request.session, account, types=MFA_METHOD_TYPES)


class MFAReauthenticationResponse(ReauthenticationResponse):
    """allauth's reauthentication 401, offering only the MFA code flow."""

    def _get_flows(self, request: "HttpRequest", user: Any) -> list[Any]:
        flows: list[Any] = super()._get_flows(request, user)
        return [flow for flow in flows if flow.get("id") == _MFA_REAUTHENTICATE_FLOW]


class PasskeyReauthenticationResponse(MFAReauthenticationResponse):
    """The same 401, offering only a passkey, never a code (#979)."""

    def _get_flows(self, request: "HttpRequest", user: Any) -> list[Any]:
        flows = super()._get_flows(request, user)
        return [{**flow, "types": list(_PASSKEY)} for flow in flows]


class _LocksSignedInAccount:
    """Lock the signed-in Account's row first, inside the atomic dispatch,
    and refuse a request whose session ended while it waited (#859), before
    allauth reads the input."""

    def dispatch(
        self, request: "HttpRequest", *args: Any, **kwargs: Any
    ) -> "HttpResponseBase":
        if request.user.is_authenticated:
            _lock_account(request.user.pk)
            if signed_in_account(request, request.user.pk) is None:
                return ended_session_answer(request)
        response: HttpResponseBase = super().dispatch(  # type: ignore[misc]
            request, *args, **kwargs
        )
        return response


class _EndsLoginAfterPasswordChange:
    """Lock the waiting login's Account first, inside the atomic dispatch,
    and end the login if the password changed since it began, or if the
    Account is gone (#801). Finds the stage as allauth's own handler does,
    so both act on the same login."""

    def dispatch(
        self, request: "HttpRequest", *args: Any, **kwargs: Any
    ) -> "HttpResponseBase":
        stage = LoginStageController.enter(request, AuthenticateStage.key)
        if stage is not None and stage.login.user is not None:
            _lock_account(stage.login.user.pk)
            # Read the Account again: a reset may have held the lock.
            stage = LoginStageController.enter(request, AuthenticateStage.key)
        if stage is not None and not stage.password_unchanged():
            clear_login(request)
        response: HttpResponseBase = super().dispatch(  # type: ignore[misc]
            request, *args, **kwargs
        )
        return response


class _GuardsMFAChanges(_LocksSignedInAccount):
    """The session and reauthentication checks of the management views.

    ``session_checked`` methods need, for an Account with MFA, a session
    that passed MFA. ``mfa_changes`` methods (adding or removing a method,
    making new recovery codes) need, for an Account with MFA, a session
    whose latest reauthentication within ACCOUNT_REAUTHENTICATION_TIMEOUT
    was a second factor step (``reauthenticated_with_mfa``, #464, ADR
    0105), so the password alone can neither add a factor nor turn MFA
    off. ``passkey_changes`` methods (adding or removing a passkey) need that
    step to be a passkey one for an Account that ``needs_passkey_step`` (#979,
    ADR 0158). It is checked first, so the app asks once, for the passkey.
    ``reauthentication_first`` methods also need allauth's recent
    reauthentication before the input is validated. Each refusal is
    allauth's 401 offering only ``mfa_reauthenticate``, except allauth's
    own, which lists every flow.
    """

    session_checked: ClassVar[frozenset[str]] = frozenset()
    mfa_changes: ClassVar[frozenset[str]] = frozenset()
    passkey_changes: ClassVar[frozenset[str]] = frozenset()
    reauthentication_first: ClassVar[frozenset[str]] = frozenset()

    def handle(
        self, request: "HttpRequest", *args: Any, **kwargs: Any
    ) -> "HttpResponseBase":
        method = request.method or ""
        if request.user.is_authenticated:
            account = _account(request.user)
            if (
                method in self.passkey_changes
                and needs_passkey_step(account)
                and not reauthenticated_with_mfa(
                    request.session, account, types=_PASSKEY
                )
            ):
                return PasskeyReauthenticationResponse(request)
            guarded = method in self.session_checked or method in self.mfa_changes
            enrolled = guarded and has_mfa(account)
            if (
                enrolled
                and method in self.session_checked
                and not session_passed_mfa(request.session, account)
            ):
                return MFAReauthenticationResponse(request)
            if (
                enrolled
                and method in self.mfa_changes
                and not reauthenticated_with_mfa(request.session, account)
            ):
                return MFAReauthenticationResponse(request)
            if method in self.reauthentication_first:
                raise_if_reauthentication_required(request, app="allauth.mfa")
        response: HttpResponseBase = super().handle(  # type: ignore[misc]
            request, *args, **kwargs
        )
        return response


@method_decorator(transaction.atomic, name="dispatch")
class AuthenticateView(
    LockoutAnswers429, _EndsLoginAfterPasswordChange, BaseAuthenticateView
):
    """allauth's MFA login stage, recording a recovery code's use. Its
    failed code lockout answers 429 (#100)."""

    failure = Kind.FAILED_SECOND_FACTORS

    def post(self, request: "HttpRequest", *args: Any, **kwargs: Any) -> "HttpResponse":
        # allauth's own steps, with the row id removed before the answer.
        self.input.save()
        _strip_mfa_ids(request)
        _record_if_recovery_code(self.input.authenticator)
        return cast("HttpResponse", self.respond_next_stage())


@method_decorator(transaction.atomic, name="dispatch")
class ReauthenticateView(
    LockoutAnswers429, _LocksSignedInAccount, BaseReauthenticateView
):
    """allauth's MFA reauthentication, recording a recovery code's use.
    Its failed code lockout answers 429 (#100)."""

    failure = Kind.FAILED_SECOND_FACTORS

    def post(self, request: "HttpRequest", *args: Any, **kwargs: Any) -> "HttpResponse":
        # allauth's own steps, with the row id removed before the answer.
        self.input.save()
        _strip_mfa_ids(request)
        _record_if_recovery_code(self.input.authenticator)
        return cast("HttpResponse", AuthenticationResponse(request))


@method_decorator(transaction.atomic, name="dispatch")
class ManageTOTPView(CountsFailures, _GuardsMFAChanges, BaseManageTOTPView):
    """allauth's TOTP view, recording each authenticator added or removed.

    A wrong code here is part of setting it up, not a failed second factor,
    so only the lockout is counted (#816)."""

    session_checked = frozenset({"POST", "DELETE"})
    mfa_changes = frozenset({"POST", "DELETE"})
    reauthentication_first = frozenset({"POST", "DELETE"})

    def post(self, request: "HttpRequest", *args: Any, **kwargs: Any) -> "HttpResponse":
        limited = over_change_limit(request, adds=True)
        if limited is not None:
            return limited
        # allauth's own steps, since activate_totp's second result (the
        # recovery codes it made, if any) decides the second event.
        totp, recovery_codes = totp_flows.activate_totp(request, self.input)
        account = _account(request.user)
        record_mfa_change(account, "added", Authenticator.Type.TOTP)
        # allauth's own signal comes after the commit (#976).
        report_sign_in_change(account.pk, SignInMethodChange.TOTP_ADDED)
        if recovery_codes is not None:
            record_mfa_change(account, "added", Authenticator.Type.RECOVERY_CODES)
        # The enrolling session has passed the second factor it just set up.
        record_authentication(request, account, "mfa", type=Authenticator.Type.TOTP)
        return cast("HttpResponse", mfa_response.TOTPResponse(request, totp))

    def delete(
        self, request: "HttpRequest", *args: Any, **kwargs: Any
    ) -> "HttpResponse":
        # Read under the Account lock, so a second removal finds nothing.
        totp = self._get_authenticator()
        if totp is None:
            nothing: HttpResponse = super().delete(request, *args, **kwargs)
            return nothing
        account = _account(request.user)
        last_method, refusal = _check_method_removal(account, [totp.pk])
        if refusal is not None:
            return refusal
        limited = over_change_limit(request)
        if limited is not None:
            return limited
        # The codes go with the last method (allauth's
        # delete_dangling_recovery_codes).
        codes_go = (
            not Authenticator.objects.filter(user_id=account.pk)
            .exclude(type=Authenticator.Type.RECOVERY_CODES)
            .exclude(pk=totp.pk)
            .exists()
            and Authenticator.objects.filter(
                user_id=account.pk, type=Authenticator.Type.RECOVERY_CODES
            ).exists()
        )
        # A savepoint: a refusal raised inside it rolls the events back
        # before allauth turns it into its 401.
        with transaction.atomic():
            record_mfa_change(account, "removed", Authenticator.Type.TOTP)
            if codes_go:
                record_mfa_change(account, "removed", Authenticator.Type.RECOVERY_CODES)
            removed: HttpResponse = super().delete(request, *args, **kwargs)
            if removed.status_code == HTTPStatus.OK:
                # A removed method ends the Account's other sessions
                # (#100), those with a user session row.
                end_other_sessions(request, account)
                if last_method:
                    # The other admins hear of it on commit (#232).
                    schedule_mfa_removed(account.pk)
            return removed


@method_decorator(transaction.atomic, name="dispatch")
class ManageRecoveryCodesView(_GuardsMFAChanges, BaseManageRecoveryCodesView):
    """allauth's recovery codes view, recording each regeneration."""

    session_checked = frozenset({"GET", "POST"})
    mfa_changes = frozenset({"POST"})
    reauthentication_first = frozenset({"POST"})

    def get(self, request: "HttpRequest", *args: Any, **kwargs: Any) -> "HttpResponse":
        """Unseen codes only within the timeout of when they were made, or
        after a TOTP or passkey reauthentication (#464, ADR 0105)."""
        if request.user.is_authenticated and not _may_see_unseen_codes(
            request, _account(request.user)
        ):
            return cast("HttpResponse", MFAReauthenticationResponse(request))
        response: HttpResponse = super().get(request, *args, **kwargs)
        return response

    def post(self, request: "HttpRequest", *args: Any, **kwargs: Any) -> "HttpResponse":
        limited = over_change_limit(request, adds=True)
        if limited is not None:
            return limited
        response: HttpResponse = super().post(request, *args, **kwargs)
        account = _account(request.user)
        record_mfa_change(account, "regenerated", Authenticator.Type.RECOVERY_CODES)
        # allauth's own signal comes after the commit (#976).
        report_sign_in_change(account.pk, SignInMethodChange.RECOVERY_CODES_MADE)
        return response


def _authenticator_data(authenticator: Authenticator) -> dict[str, Any]:
    """allauth's payload for an authenticator, a passkey by its public id."""
    data: dict[str, Any] = mfa_response._authenticator_data(authenticator)
    if authenticator.type == Authenticator.Type.WEBAUTHN:
        data["id"] = public_passkey_id(authenticator)
    return data


class PasskeyResponse(APIResponse):
    """allauth's passkey answer, with the public id."""

    def __init__(
        self,
        request: "HttpRequest",
        authenticator: Authenticator,
        meta: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(request, data=_authenticator_data(authenticator), meta=meta)


class AuthenticatorsResponse(APIResponse):
    """allauth's authenticator list, each passkey by its public id."""

    def __init__(
        self, request: "HttpRequest", authenticators: list[Authenticator]
    ) -> None:
        super().__init__(
            request, data=[_authenticator_data(row) for row in authenticators]
        )


@method_decorator(transaction.atomic, name="dispatch")
class AuthenticatorsView(_LocksSignedInAccount, BaseAuthenticatorsView):
    """allauth's authenticator list, passkeys by public ids (#117), read
    under the Account's row lock like the other MFA views."""

    def get(self, request: "HttpRequest", *args: Any, **kwargs: Any) -> "HttpResponse":
        rows = list(
            Authenticator.objects.filter(user_id=request.user.pk).order_by("pk")
        )
        return cast("HttpResponse", AuthenticatorsResponse(request, rows))


@method_decorator(transaction.atomic, name="dispatch")
class ManageWebAuthnView(_GuardsMFAChanges, BaseManageWebAuthnView):
    """allauth's passkey view (#117): creation options, add, rename, and
    remove, each after the session rule and a recent reauthentication,
    with passkeys named by public ids. Adding and removing are audited."""

    input_class: ClassVar[dict[str, Any]] = {
        "POST": AddPasskeyInput,
        "PUT": UpdatePasskeyInput,
        "DELETE": DeletePasskeyInput,
    }
    session_checked = frozenset({"GET", "POST", "PUT", "DELETE"})
    # The creation options (GET) start an add; a rename (PUT) changes no
    # method.
    mfa_changes = frozenset({"GET", "POST", "DELETE"})
    passkey_changes = mfa_changes
    reauthentication_first = frozenset({"GET", "POST", "PUT", "DELETE"})

    def get(self, request: "HttpRequest", *args: Any, **kwargs: Any) -> "HttpResponse":
        """allauth's creation options, with user verification required for
        staff (#466, ADR 0158)."""
        options = creation_options(
            request,
            _account(request.user),
            passwordless="passwordless" in request.GET,
        )
        return cast("HttpResponse", mfa_response.AddWebAuthnResponse(request, options))

    def post(self, request: "HttpRequest", *args: Any, **kwargs: Any) -> "HttpResponse":
        limited = over_change_limit(request, adds=True)
        if limited is not None:
            return limited
        # allauth's own steps, since add_authenticator's second result
        # (the recovery codes it made, if any) decides the second event.
        passkey, recovery_codes = webauthn_flows.add_authenticator(
            request,
            name=self.input.cleaned_data["name"],
            credential=self.input.cleaned_data["credential"],
        )
        account = _account(request.user)
        record_mfa_change(account, "added", Authenticator.Type.WEBAUTHN)
        if recovery_codes is not None:
            record_mfa_change(account, "added", Authenticator.Type.RECOVERY_CODES)
        # The enrolling session has passed the second factor it just set up.
        record_authentication(request, account, "mfa", type=Authenticator.Type.WEBAUTHN)
        return cast(
            "HttpResponse",
            PasskeyResponse(
                request,
                passkey,
                meta={"recovery_codes_generated": recovery_codes is not None},
            ),
        )

    def put(self, request: "HttpRequest", *args: Any, **kwargs: Any) -> "HttpResponse":
        passkey: Authenticator = self.input.cleaned_data["id"]
        webauthn_flows.rename_authenticator(
            request, passkey, self.input.cleaned_data["name"]
        )
        return cast("HttpResponse", PasskeyResponse(request, passkey))

    def delete(
        self, request: "HttpRequest", *args: Any, **kwargs: Any
    ) -> "HttpResponse":
        # Read under the Account lock, by the input.
        passkeys: list[Authenticator] = self.input.cleaned_data["authenticators"]
        account = _account(request.user)
        last_method, refusal = _check_method_removal(
            account, [passkey.pk for passkey in passkeys]
        )
        if refusal is not None:
            return refusal
        limited = over_change_limit(request)
        if limited is not None:
            return limited
        # The codes go with the last method (allauth's
        # delete_dangling_recovery_codes).
        codes_go = (
            not Authenticator.objects.filter(user_id=account.pk)
            .exclude(type=Authenticator.Type.RECOVERY_CODES)
            .exclude(pk__in=[passkey.pk for passkey in passkeys])
            .exists()
            and Authenticator.objects.filter(
                user_id=account.pk, type=Authenticator.Type.RECOVERY_CODES
            ).exists()
        )
        # A savepoint: a refusal raised inside it rolls the events back
        # before allauth turns it into its 401. One email for every passkey
        # removed (#976): allauth sends its signal for each.
        with transaction.atomic(), one_notice():
            for _ in passkeys:
                record_mfa_change(account, "removed", Authenticator.Type.WEBAUTHN)
            if codes_go:
                record_mfa_change(account, "removed", Authenticator.Type.RECOVERY_CODES)
            removed: HttpResponse = super().delete(request, *args, **kwargs)
            if removed.status_code == HTTPStatus.OK:
                # A removed method ends the Account's other sessions
                # (#100), those with a user session row.
                end_other_sessions(request, account)
                if last_method:
                    # The other admins hear of it on commit (#232).
                    schedule_mfa_removed(account.pk)
            return removed


def _request_options_response(
    request: "HttpRequest", account: "_User"
) -> "HttpResponse":
    return cast(
        "HttpResponse",
        mfa_response.WebAuthnRequestOptionsResponse(request, request_options(account)),
    )


@method_decorator(transaction.atomic, name="dispatch")
class AuthenticateWebAuthnView(
    LockoutAnswers429, _EndsLoginAfterPasswordChange, BaseAuthenticateWebAuthnView
):
    """allauth's MFA login stage with a passkey (#117), from an allowed
    origin, or from the admin's for active staff (#466). Its failed attempt lockout answers 429."""

    failure = Kind.FAILED_SECOND_FACTORS
    input_class: ClassVar[dict[str, Any]] = {"POST": AuthenticatePasskeyInput}

    def get(self, request: "HttpRequest", *args: Any, **kwargs: Any) -> "HttpResponse":
        """allauth's request options, with user verification required for
        staff (#466, ADR 0158)."""
        return _request_options_response(request, self.stage.login.user)

    def post(self, request: "HttpRequest", *args: Any, **kwargs: Any) -> "HttpResponse":
        # allauth's own steps, with the row id removed before the answer.
        self.input.save()
        _strip_mfa_ids(request)
        return cast("HttpResponse", self.respond_next_stage())


@method_decorator(transaction.atomic, name="dispatch")
class ReauthenticateWebAuthnView(
    LockoutAnswers429, _LocksSignedInAccount, BaseReauthenticateWebAuthnView
):
    """allauth's passkey reauthentication (#117), from an allowed origin,
    or from the admin's for active staff (#466). Its failed attempt lockout answers 429."""

    failure = Kind.FAILED_SECOND_FACTORS
    input_class: ClassVar[dict[str, Any]] = {"POST": ReauthenticatePasskeyInput}

    def get(self, request: "HttpRequest", *args: Any, **kwargs: Any) -> "HttpResponse":
        """allauth's request options, with user verification required for
        staff (#466, ADR 0158)."""
        return _request_options_response(request, _account(request.user))

    def post(self, request: "HttpRequest", *args: Any, **kwargs: Any) -> "HttpResponse":
        # allauth's own steps, with the row id removed before the answer.
        webauthn_flows.reauthenticate(request, self.input.cleaned_data["credential"])
        _strip_mfa_ids(request)
        return cast("HttpResponse", AuthenticationResponse(request))


@method_decorator(transaction.atomic, name="dispatch")
class LoginWebAuthnView(CountsFailures, BaseLoginWebAuthnView):
    """allauth's passkey login (#117), keeping its per-IP rate limit, with
    the Account found by the credential (``LoginPasskeyInput``).

    The input reads the passkey and verifies the assertion without a
    lock. Then the Account's row is locked first, before anything is
    written, and the passkey and its Account are read again under that
    lock: a passkey removed meanwhile is refused with allauth's
    ``incorrect_code``, so is one from the admin's origin when the Account
    is no longer active staff (#466, ADR 0158), and the login uses the
    Account as it is now. A
    session signed in to another Account is logged out first, so the
    passkey's MFA step survives the login.
    allauth's login rules then apply (an inactive Account, the email
    verification stage, OPEN's adapter)."""

    # The passkey is the whole sign-in here.
    failure = Kind.FAILED_SIGN_INS
    input_class: ClassVar[dict[str, Any]] = {"POST": LoginPasskeyInput}

    def post(self, request: "HttpRequest", *args: Any, **kwargs: Any) -> "HttpResponse":
        checked: Authenticator = self.input.cleaned_data["credential"]
        _lock_account(checked.user_id)
        passkey = (
            Authenticator.objects.select_related("user")
            .filter(
                pk=checked.pk,
                user_id=checked.user_id,
                type=Authenticator.Type.WEBAUTHN,
            )
            .first()
        )
        if passkey is None or not origin_allowed_for(
            self.input.origin, passkey.user_id
        ):
            self.input.add_error(
                "credential", get_mfa_adapter().validation_error("incorrect_code")
            )
            return cast("HttpResponse", self.handle_invalid_input(self.input))
        if request.user.is_authenticated and request.user.pk != passkey.user_id:
            # allauth records the passkey step, then Django's login flushes
            # a session of another Account, step and all: end that session
            # first, through allauth's logout.
            logout(request)
        login = Login(user=passkey.user, redirect_url=None)
        webauthn_flows.perform_passwordless_login(request, passkey, login)
        _strip_mfa_ids(request)
        return cast("HttpResponse", AuthenticationResponse(request))
