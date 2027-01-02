"""The signed-in Account, at /api/v1/accounts/ (issues #30, #116, #237).

Reading the Account, deleting it, and the two agreements operations use
``account_auth_unheld``: they keep working while the Account must accept
a new agreement version (ADR 0082). The MFA and CSRF checks still apply.
"""

from contextlib import suppress
from typing import Any

from django.contrib.auth import logout
from django.http import Http404, HttpRequest
from ninja import Router, Schema, Status
from ninja.errors import ValidationError as NinjaValidationError
from pydantic import Field

from apps.accounts.agreements import (
    AccountGone,
    AgreementsNotAccepted,
    AgreementStatus,
    accept_pending,
    agreement_statuses,
)
from apps.accounts.deletion import AccountAlreadyDeleted, delete_account
from apps.accounts.forms import ACCEPT_PRIVACY, ACCEPT_TERMS
from apps.accounts.models import Agreement
from config.api_errors import ErrorResponse
from config.auth import (
    account_auth,
    account_auth_unheld,
    require_recent_reauthentication,
)
from config.conflicts import Conflict, ConflictCode, conflict_responses
from config.throttling import account_throttle

router = Router(tags=["accounts"], auth=account_auth, throttle=account_throttle)

STAFF_DELETION_MESSAGE = "A staff account cannot be deleted here."


class CurrentAccount(Schema):
    """The signed-in Account."""

    email: str


@router.get(
    "/me",
    response=CurrentAccount,
    operation_id="get_current_account",
    auth=account_auth_unheld,
)
def get_current_account(request: HttpRequest) -> CurrentAccount:
    """Return the Account that the session token or session cookie belongs to."""
    return CurrentAccount(email=request.auth.email)  # type: ignore[attr-defined]


@router.delete(
    "/me",
    response={204: None, 403: ErrorResponse, 409: ErrorResponse},
    operation_id="delete_current_account",
    openapi_extra=conflict_responses(ConflictCode.STAFF_DELETION),
    auth=account_auth_unheld,
)
def delete_current_account(request: HttpRequest) -> Status[None]:
    """Delete your Account and your personal data.

    Reauthenticate first, through allauth's `auth/reauthenticate` (your
    password) or `auth/2fa/reauthenticate` (a two-factor code); without a
    recent one you get 403 with code `reauthentication_required`. Your
    email address, name, birth year and month, gender division, city and
    region, clubs, estimated rating, privacy settings, sessions, two-factor
    methods,
    organizer memberships, and club roles go. Matches you played stay in
    the ledger, with your player shown as "Deleted player" with no code, so
    other players' ratings do not change. Every session of the Account
    ends, this one included. The same email address can sign up again
    afterwards. Each approved application that you registered for an
    organizer you are an admin of is suspended. A staff or superuser
    Account gets 409. An Account that
    must use two-factor authentication sets up a method first (403
    `mfa_required`).
    """
    account = request.auth  # type: ignore[attr-defined]
    require_recent_reauthentication(request)
    if account.is_staff or account.is_superuser:
        raise Conflict(ConflictCode.STAFF_DELETION, STAFF_DELETION_MESSAGE)
    # Deleted by a concurrent request: the same answer as success.
    with suppress(AccountAlreadyDeleted):
        delete_account(account, actor=account)
    # The sessions are gone from the store; drop this request's too, so
    # Django's middleware does not save the browser session back.
    logout(request)
    return Status(204, None)


# Each agreement's body field and the message when it is not accepted.
_ACCEPT_FIELDS: dict[str, tuple[str, str]] = {
    Agreement.TERMS_OF_SERVICE.value: ("accepted_terms", ACCEPT_TERMS),
    Agreement.PRIVACY_POLICY.value: ("accepted_privacy", ACCEPT_PRIVACY),
}


class AgreementStatusOut(Schema):
    """One agreement: its current version, the highest version the Account
    accepted (null when none), and whether it must accept the current one."""

    agreement: Agreement
    current_version: int
    accepted_version: int | None
    pending: bool


class AgreementsOut(Schema):
    """Every agreement, Terms of Service first."""

    agreements: list[AgreementStatusOut]


# Any JSON value is read, so a pending agreement sent as anything but
# `true` gets sign-up's fixed message, and a field for an agreement that
# is not pending is ignored whatever its type. The document still shows a
# boolean, the only value that accepts.
_BOOLEAN_ANSWER = Field(default=None, json_schema_extra={"type": "boolean"})


class AcceptAgreementsIn(Schema):
    """The Account's answers. Each pending agreement's field must be JSON
    `true`; a field for an agreement that is not pending is ignored."""

    accepted_terms: Any = _BOOLEAN_ANSWER
    accepted_privacy: Any = _BOOLEAN_ANSWER


def _agreements_out(statuses: list[AgreementStatus]) -> AgreementsOut:
    return AgreementsOut(
        agreements=[
            AgreementStatusOut(
                agreement=Agreement(status.agreement),
                current_version=status.current_version,
                accepted_version=status.accepted_version,
                pending=status.pending,
            )
            for status in statuses
        ]
    )


@router.get(
    "/me/agreements",
    response=AgreementsOut,
    operation_id="get_agreements",
    auth=account_auth_unheld,
)
def get_agreements(request: HttpRequest) -> AgreementsOut:
    """List the Terms of Service and Privacy Policy with their current
    versions and which ones you must accept.

    Call it when any operation answers 403 with code
    `agreements_required`. Show each agreement whose `pending` is true,
    then send `accept_agreements`. Only an agreement whose version changed
    since you last accepted it is pending. This operation works while you
    are asked to accept.
    """
    return _agreements_out(agreement_statuses(request.auth))  # type: ignore[attr-defined]


@router.post(
    "/me/agreements",
    response={200: AgreementsOut, 404: ErrorResponse},
    operation_id="accept_agreements",
    auth=account_auth_unheld,
)
def accept_agreements(
    request: HttpRequest, payload: AcceptAgreementsIn
) -> AgreementsOut:
    """Accept the current version of each pending agreement.

    Send `accepted_terms` and `accepted_privacy` as JSON `true` for each
    agreement `get_agreements` lists as pending. A pending one that is
    missing, null, false, or any other value (a string such as `"true"`,
    a number) gets 422 with one error on its field, code `required` and
    sign-up's message, and nothing is recorded. A field for an agreement
    that is not pending is ignored, whatever its value. Each acceptance is
    recorded with the agreement, its current version, and the time, and
    the answer is the same list as `get_agreements`. With nothing
    pending, nothing is recorded. After it, the operations that answered
    `agreements_required` work again. 404 when the Account was deleted
    while the request ran.
    """
    answers = {
        agreement: getattr(payload, field)
        for agreement, (field, _) in _ACCEPT_FIELDS.items()
    }
    try:
        statuses = accept_pending(request.auth, answers)  # type: ignore[attr-defined]
    except AgreementsNotAccepted as refused:
        raise NinjaValidationError(
            [
                {
                    "loc": ("body", _ACCEPT_FIELDS[agreement][0]),
                    "type": "required",
                    "msg": _ACCEPT_FIELDS[agreement][1],
                }
                for agreement in refused.agreements
            ]
        ) from None
    except AccountGone:
        raise Http404 from None
    return _agreements_out(statuses)
