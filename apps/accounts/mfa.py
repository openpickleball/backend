"""Two-factor authentication rules (issue #99, ADR 0043).

allauth.mfa stores each Account's authenticators. These helpers answer
the questions OPEN's rules ask of them, always from the database by the
Account's id, never from an instance cache:

- ``has_mfa``: the Account has a method, TOTP or a passkey (WebAuthn,
  #117). Recovery codes alone never count: they are a fallback for a
  method, not one.
- ``has_totp``: the Account has a TOTP authenticator.
- ``has_admin_method``: the Account has a method the admin's login page
  takes (``config/admin.py``, #466, ADR 0158): TOTP or a passkey when
  ``ADMIN_WEBAUTHN_ORIGIN`` is set, TOTP only when it is empty, since a
  passkey from the admin's origin is then refused. With
  ``ADMIN_REQUIRE_PASSKEY`` on, a passkey only (#979).
- ``has_passkey`` and ``has_code_method`` (TOTP or recovery codes): what
  the admin's login page offers a signed-in Account.
- ``is_staff_or_superuser``: whether the stored Account has ``is_staff`` or
  ``is_superuser``. A password reset keeps such an Account's passkeys (ADR
  0158).
- ``needs_user_verification``: whether every passkey step of the Account
  needs user verification (staff and superusers, #466, ADR 0158).
- ``needs_passkey_step``: whether adding or removing a passkey of the
  Account needs a passkey step (staff and superusers who have one, with
  ``ADMIN_REQUIRE_PASSKEY`` on, #979, ADR 0158).
- ``accounts_with_mfa``: the ids of those Accounts, for ``pk__in=`` and
  ``account_id__in=`` filters in queries that mirror ``has_mfa``.
  ``accounts_with_passkey`` is the same for ``has_passkey``.
- ``mfa_required``: the Account must have a method before it uses the
  API (``config/auth.py``): staff, superusers, moderators, and owners of
  a production (non-sandbox) Partner Application. The admin needs a
  method for every staff Account (``config/admin.py``), and Organizer
  authority needs one for every member (``apps.matches.permissions``).
  ``lacks_required_mfa`` asks both questions in one query, and
  ``mfa_status`` returns both answers in one query, with the API's
  agreements hold (#237) read in the same query when asked.
- ``session_passed_mfa``: the session passed the second factor (an MFA
  login, a passkey login, an MFA reauthentication, or enrolling in it).
  The API
  (``config/auth.py``) and the MFA management views
  (``apps/accounts/mfa_views.py``) need it for an Account with MFA, so a
  password-only session (one made before the Account enrolled, or by a
  password login outside allauth's MFA stage, such as Django's own) gets
  no MFA-protected access. A login that stops after the password, at the
  MFA stage, is not signed in at all. The admin needs it too
  (``config/admin.py``).
- ``last_mfa_at``: when the session last passed the second factor, for
  the Organizer step-up (``config/auth.py``, #232).
- ``last_admin_step_at``: the same for the admin's session and
  reauthentication limits (``config/admin.py``). With
  ``ADMIN_REQUIRE_PASSKEY`` on, only a passkey step counts (#979).
- ``last_authenticated_at``: when the session last took any
  authentication step, for the step-up of an Account without MFA.
- ``reauthenticated_with_mfa``: the session's latest reauthentication,
  within ``ACCOUNT_REAUTHENTICATION_TIMEOUT``, was a second factor step
  (a code, a recovery code, or a passkey), for adding an address to an
  Account with MFA (``apps.accounts.receivers.lift_add_email_block``,
  #464, ADR 0105).
- ``record_mfa_change``: the one Audit Event per MFA change, written in
  the change's transaction (``apps/accounts/mfa_views.py``).
"""

import math
import time
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Literal, cast

from allauth.account import app_settings as account_settings
from allauth.account.authentication import get_authentication_records
from allauth.mfa.models import Authenticator
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.sessions.backends.base import SessionBase
from django.db.models import (
    BooleanField,
    Exists,
    ExpressionWrapper,
    OuterRef,
    Q,
    QuerySet,
    Value,
)
from oauth2_provider.models import get_application_model

from apps.audit.models import AuditAction
from apps.audit.services import record_event

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

    from apps.partners.models import PartnerApplication

# The authenticator types that are a method. Recovery codes are not.
MFA_METHOD_TYPES: tuple[str, ...] = (
    Authenticator.Type.TOTP,
    Authenticator.Type.WEBAUTHN,
)

MFAChange = Literal["added", "removed", "regenerated", "used"]


def _saved_account_pk(actor: object) -> int | None:
    """The row id of a saved Account, or None for anything else."""
    if not isinstance(actor, get_user_model()):
        return None
    pk: int | None = actor.pk
    return pk


def _has_any(actor: object, types: tuple[str, ...]) -> bool:
    """True when ``actor`` is a saved Account with an authenticator of one of
    ``types``, read from the database by id."""
    pk = _saved_account_pk(actor)
    if pk is None:
        return False
    found: bool = Authenticator.objects.filter(user_id=pk, type__in=types).exists()
    return found


def has_mfa(actor: object) -> bool:
    """True when ``actor`` is a saved Account with a method (TOTP or a
    passkey)."""
    return _has_any(actor, MFA_METHOD_TYPES)


def has_totp(actor: object) -> bool:
    """True when ``actor`` is a saved Account with a TOTP authenticator."""
    return _has_any(actor, (Authenticator.Type.TOTP,))


def has_passkey(actor: object) -> bool:
    """True when ``actor`` is a saved Account with a passkey."""
    return _has_any(actor, (Authenticator.Type.WEBAUTHN,))


def has_code_method(actor: object) -> bool:
    """True when ``actor`` is a saved Account that can type a code: TOTP or
    recovery codes. Never the question of whether it has MFA."""
    return _has_any(actor, (Authenticator.Type.TOTP, Authenticator.Type.RECOVERY_CODES))


def has_admin_method(actor: object) -> bool:
    """True when ``actor`` is a saved Account with a method the admin takes:
    TOTP, and with ``ADMIN_WEBAUTHN_ORIGIN`` set a passkey too (ADR 0158).
    With ``ADMIN_REQUIRE_PASSKEY`` on, a passkey only (#979). The admin's own
    rule and the rule for granting staff status."""
    if settings.ADMIN_REQUIRE_PASSKEY:
        return has_passkey(actor)
    return has_mfa(actor) if settings.ADMIN_WEBAUTHN_ORIGIN else has_totp(actor)


def is_staff_or_superuser(account: object) -> bool:
    """True when ``account`` is a saved Account with ``is_staff`` or
    ``is_superuser``, active or not, read from the database by id."""
    pk = _saved_account_pk(account)
    if pk is None:
        return False
    found: bool = (
        get_user_model()
        .objects.filter(Q(is_staff=True) | Q(is_superuser=True), pk=pk)
        .exists()
    )
    return found


def needs_user_verification(account: object) -> bool:
    """True when every passkey step of ``account`` (passkey login, the step
    after a password, a reauthentication, and adding one) needs user
    verification, the device's PIN, fingerprint, or face check: staff and
    superusers. A passkey step opens the admin, so a touch alone never
    counts there (#466, ADR 0158). It does not depend on
    ``ADMIN_WEBAUTHN_ORIGIN``."""
    return is_staff_or_superuser(account)


def needs_passkey_step(account: object) -> bool:
    """True when adding or removing a passkey of ``account`` needs a passkey
    step (``apps/accounts/mfa_views.py``): staff and superusers who have one,
    with ``ADMIN_REQUIRE_PASSKEY`` on (#979, ADR 0158). Only a passkey then
    opens the admin, so a phished code must not be able to add one. Without a
    passkey there is no such step to take, so a first one is added as before."""
    return bool(
        settings.ADMIN_REQUIRE_PASSKEY
        and is_staff_or_superuser(account)
        and has_passkey(account)
    )


def accounts_with_mfa() -> QuerySet[Authenticator, dict[str, int]]:
    """The ``user_id`` of every Account with a method, as a subquery."""
    ids: QuerySet[Authenticator, dict[str, int]] = Authenticator.objects.filter(
        type__in=MFA_METHOD_TYPES
    ).values("user_id")
    return ids


def accounts_with_passkey() -> QuerySet[Authenticator, dict[str, int]]:
    """The ``user_id`` of every Account with a passkey, as a subquery."""
    ids: QuerySet[Authenticator, dict[str, int]] = Authenticator.objects.filter(
        type=Authenticator.Type.WEBAUTHN
    ).values("user_id")
    return ids


def _requires_mfa() -> Q:
    """The rule ``mfa_required`` applies, as a filter on Accounts.

    Staff, a superuser, a moderator (an active Account holding
    ``matches.moderate_match`` itself or through a group, as Django's
    ``ModelBackend.has_perm`` reads it), or the owner of a Partner
    Application with production access (``is_sandbox`` false, #29).
    """
    # Imported here: apps.matches.permissions imports this module.
    from apps.matches.permissions import MODERATE_PERMISSION

    account_model = get_user_model()
    app_label, codename = MODERATE_PERMISSION.split(".")
    permission = Permission.objects.filter(
        content_type__app_label=app_label, codename=codename
    ).values("pk")
    own_permission = account_model.user_permissions.through.objects.filter(
        user_id=OuterRef("pk"), permission_id__in=permission
    )
    group_permission = account_model.groups.through.objects.filter(
        user_id=OuterRef("pk"),
        group_id__in=Group.permissions.through.objects.filter(
            permission_id__in=permission
        ).values("group_id"),
    )
    application_model = cast("type[PartnerApplication]", get_application_model())
    production_application = application_model._default_manager.filter(
        user_id=OuterRef("pk"), is_sandbox=False
    )
    return (
        Q(is_staff=True)
        | Q(is_superuser=True)
        | Q(is_active=True) & (Q(Exists(own_permission)) | Q(Exists(group_permission)))
        | Q(Exists(production_application))
    )


def mfa_required(actor: object) -> bool:
    """True when ``actor`` must have a method before using the API.

    A saved Account that ``_requires_mfa`` matches, read from the database
    by id in one query.
    """
    pk = _saved_account_pk(actor)
    if pk is None:
        return False
    required: bool = get_user_model().objects.filter(_requires_mfa(), pk=pk).exists()
    return required


def lacks_required_mfa(actor: object) -> bool:
    """True when ``actor`` needs a method (``mfa_required``) and has none
    (``has_mfa``), in one query. The API uses ``mfa_status`` instead, since
    it also needs ``has_mfa`` alone for its session rule."""
    pk = _saved_account_pk(actor)
    if pk is None:
        return False
    lacks: bool = (
        get_user_model()
        .objects.filter(_requires_mfa(), pk=pk)
        .exclude(pk__in=accounts_with_mfa())
        .exists()
    )
    return lacks


@dataclass(frozen=True)
class MFAStatus:
    """Whether an Account must have a method, and whether it has one.

    ``held`` is the answer to the extra filter ``mfa_status`` was given
    (the API's agreements hold, #237), False when it was given none.
    """

    required: bool
    enrolled: bool
    held: bool = False


def mfa_status(actor: object, *, hold: Q | None = None) -> MFAStatus:
    """``mfa_required`` and ``has_mfa`` for ``actor``, in one query.

    ``hold`` is a filter on Accounts read in the same query, so the API's
    agreements check (``apps.accounts.agreements.agreements_pending``,
    ADR 0082) costs no query of its own. All False for an unsaved or
    anonymous actor.
    """
    pk = _saved_account_pk(actor)
    if pk is None:
        return MFAStatus(required=False, enrolled=False)
    held = (
        ExpressionWrapper(hold, output_field=BooleanField())
        if hold is not None
        else Value(False)
    )
    row = (
        get_user_model()
        .objects.filter(pk=pk)
        .annotate(
            required=ExpressionWrapper(_requires_mfa(), output_field=BooleanField()),
            enrolled=Exists(
                Authenticator.objects.filter(
                    user_id=OuterRef("pk"), type__in=MFA_METHOD_TYPES
                )
            ),
            held=held,
        )
        .values_list("required", "enrolled", "held")
        .first()
    )
    if row is None:
        return MFAStatus(required=False, enrolled=False)
    return MFAStatus(required=bool(row[0]), enrolled=bool(row[1]), held=bool(row[2]))


def session_passed_mfa(session: SessionBase, account: "_User") -> bool:
    """True when ``session`` holds a second factor record for ``account``.

    allauth records each authentication step of a session, bound to the
    Account that took it. A login that passed the MFA stage, or an MFA
    reauthentication, leaves a record with method ``mfa``.
    """
    records = get_authentication_records(SimpleNamespace(session=session), account)
    return any(record.get("method") == "mfa" for record in records)


def _latest_at(
    session: SessionBase,
    account: "_User",
    *,
    mfa_only: bool,
    types: tuple[str, ...] | None = None,
) -> float | None:
    records = get_authentication_records(SimpleNamespace(session=session), account)
    times = [
        float(record["at"])
        for record in records
        if isinstance(record, dict)
        and (not mfa_only or record.get("method") == "mfa")
        and (types is None or record.get("type") in types)
        and isinstance(record.get("at"), int | float)
        and not isinstance(record.get("at"), bool)
        and math.isfinite(record["at"])
    ]
    return max(times, default=None)


def last_mfa_at(session: SessionBase, account: "_User") -> float | None:
    """When ``account`` last passed the second factor in ``session``.

    The latest ``at`` (seconds since the epoch, allauth's ``time.time()``)
    of the session's ``mfa`` records bound to ``account``, or None when it
    has none. A record without a finite number for its time is skipped.
    The Organizer step-up reads it (``config.auth.require_step_up``), and so
    does ``last_admin_step_at`` with ``ADMIN_REQUIRE_PASSKEY`` off.
    """
    return _latest_at(session, account, mfa_only=True)


def last_admin_step_at(session: SessionBase, account: "_User") -> float | None:
    """When ``account`` last took a step in ``session`` that the admin takes,
    for the admin's time limits (``config/admin.py``).

    ``last_mfa_at``, or with ``ADMIN_REQUIRE_PASSKEY`` on the latest passkey
    step (#979, ADR 0158). A code then counts for nothing, so a later one
    neither extends nor replaces the passkey step. A record that does not say
    its type is no passkey step.
    """
    if settings.ADMIN_REQUIRE_PASSKEY:
        return _latest_at(
            session, account, mfa_only=True, types=(Authenticator.Type.WEBAUTHN,)
        )
    return last_mfa_at(session, account)


def last_authenticated_at(session: SessionBase, account: "_User") -> float | None:
    """When ``account`` last took any authentication step in ``session``.

    Like ``last_mfa_at``, but over every allauth record (a login or a
    reauthentication, by password or MFA). The step-up reads it for an
    Account without MFA (``config.auth.require_step_up``).
    """
    return _latest_at(session, account, mfa_only=False)


def reauthenticated_with_mfa(
    session: SessionBase,
    account: "_User",
    *,
    types: tuple[str, ...] | None = None,
) -> bool:
    """True when the latest reauthentication of ``account`` in ``session``
    was a second factor step and is within ACCOUNT_REAUTHENTICATION_TIMEOUT.

    The records and the window are allauth's own reauthentication check
    (``did_recently_reauthenticate``): only records allauth marks
    ``reauthenticated`` with a method in ACCOUNT_REAUTHENTICATION_METHODS
    count, so a login alone never does. The latest of them must have
    method ``mfa`` (a TOTP code, a recovery code, or a passkey), so a
    password reauthentication after a code does not count (#464, ADR 0105).
    A record without a finite number for its time counts as none. With
    ``types``, the step must also be one of those authenticator types (to
    show unseen recovery codes, TOTP or a passkey, never a recovery code).
    """
    records = get_authentication_records(SimpleNamespace(session=session), account)
    reauthentications = [
        record
        for record in records
        if isinstance(record, dict)
        and record.get("reauthenticated") is True
        and record.get("method") in account_settings.REAUTHENTICATION_METHODS
    ]
    if not reauthentications:
        return False
    latest = reauthentications[-1]
    at = latest.get("at")
    if not isinstance(at, int | float) or isinstance(at, bool) or not math.isfinite(at):
        return False
    return (
        latest.get("method") == "mfa"
        and (types is None or latest.get("type") in types)
        and time.time() - at < account_settings.REAUTHENTICATION_TIMEOUT
    )


def record_mfa_change(
    account: "_User", change: MFAChange, kind: str, *, console_reason: str = ""
) -> None:
    """Record one ``mfa.change`` Audit Event for ``account``.

    ``kind`` is the authenticator type (``totp``, ``recovery_codes``, or
    ``webauthn``). ``console_reason`` is the typed reason of a removal a
    person made for the Account at the console: that event has no actor.
    Never a secret, a code, or a seed. Call it inside the change's
    ``transaction.atomic()``.
    """
    record_event(
        action=AuditAction.MFA_CHANGE,
        actor=None if console_reason else account,
        target=account,
        after={"change": change, "type": kind},
        reason=console_reason,
    )
