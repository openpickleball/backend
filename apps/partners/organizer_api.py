"""An Organizer's Partner Applications and its Organizer Application
Grants (#231, ADR 0118), on ``organizer_router``, mounted at
/api/v1/organizer/.

Through ``apps.partners.grants``:

- ``GET .../organizers/{code}/partner-applications``
  (``list_organizer_partner_applications``): the applications the
  Organizer owns and the ones it granted, with each one's client_id,
  name, and status (#517), suspended and revoked ones included. For a
  member (either role), verified or not.
- ``POST .../organizers/{code}/application-grants``
  (``grant_organizer_application``): an admin of a verified Organizer
  grants an approved application by its client_id.
- ``DELETE .../organizers/{code}/application-grants/{application}``
  (``remove_organizer_application_grant``): an admin removes a grant.

An Account without MFA gets 403 ``mfa_required`` before any database
lookup (ADR 0043), and a grant or removal also needs a recent two-factor
step (``require_step_up``, ADR 0057), still before any lookup, since it
changes who may submit for the Organizer. Anyone else, and an unknown or
malformed Organizer code or grant, gets the same 404. A client_id that
cannot be granted, for any reason, gets one fixed 422 on
``body.application`` that never repeats it; one the Organizer already
owns or granted gets 409 ``already_granted``.
"""

from typing import TYPE_CHECKING

from django.http import Http404, HttpRequest
from ninja import Router, Status
from ninja.errors import ValidationError as NinjaValidationError

from apps.accounts.mfa import has_mfa
from apps.clubs.api import OrganizerCode
from apps.clubs.models import Organizer
from apps.matches.api import request_account
from apps.partners import grants
from apps.partners.schemas import ApplicationGrantIn, OrganizerApplicationOut
from apps.public_ids.api import get_by_public_code
from config.api_errors import ErrorResponse
from config.auth import MFARequired, account_auth, require_step_up
from config.conflicts import Conflict, ConflictCode, conflict_responses
from config.throttling import account_throttle

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

organizer_router = Router(
    tags=["partner applications"], auth=account_auth, throttle=account_throttle
)


def _mfa_account(request: HttpRequest) -> "_User":
    """The signed-in Account, or 403 ``mfa_required`` without a method,
    before any database lookup."""
    account = request_account(request)
    if not has_mfa(account):
        raise MFARequired
    return account


def _organizer_id(code: str) -> int:
    return int(get_by_public_code(Organizer.objects.only("pk"), code).pk)


def _out(view: grants.ApplicationView) -> OrganizerApplicationOut:
    return OrganizerApplicationOut(
        application=view.application,
        name=view.name,
        relation=view.relation,
        status=view.status,
        granted_at=view.granted_at,
    )


@organizer_router.get(
    "/organizers/{code}/partner-applications",
    response={
        200: list[OrganizerApplicationOut],
        403: ErrorResponse,
        404: ErrorResponse,
    },
    operation_id="list_organizer_partner_applications",
)
def list_organizer_partner_applications(
    request: HttpRequest, code: OrganizerCode
) -> list[OrganizerApplicationOut]:
    """The Partner Applications that act for the Organizer: the ones it
    owns, then the ones it granted, each by client_id.

    Suspended and revoked applications stay listed, with their grants,
    so an admin can still remove a grant. Only an `active` one may act.

    For a member (either role) with two-factor authentication, verified
    or not.
    """
    account = _mfa_account(request)
    organizer_id = _organizer_id(code)
    try:
        views = grants.list_organizer_applications(organizer_id, actor=account)
    except grants.NotFound:
        raise Http404 from None
    return [_out(view) for view in views]


@organizer_router.post(
    "/organizers/{code}/application-grants",
    response={
        201: OrganizerApplicationOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="grant_organizer_application",
    openapi_extra=conflict_responses(ConflictCode.ALREADY_GRANTED),
)
def grant_organizer_application(
    request: HttpRequest, code: OrganizerCode, payload: ApplicationGrantIn
) -> Status[OrganizerApplicationOut]:
    """Let a Partner Application submit matches for the Organizer's
    Events, by its client_id. For an admin of a verified Organizer with
    two-factor authentication.

    Only an approved application out of the sandbox can be granted; any
    other client_id gets the same 422. 409 when the Organizer already
    owns or granted it.

    A two-factor step older than a few minutes gets 403
    `reauthentication_required`: confirm your two-factor method again
    (`auth/2fa/reauthenticate` with a code, or
    `auth/webauthn/reauthenticate` with a passkey), then retry.
    """
    account = _mfa_account(request)
    require_step_up(request)
    organizer_id = _organizer_id(code)
    try:
        view = grants.grant_application(
            organizer_id, payload.application, actor=account
        )
    except grants.NotFound:
        raise Http404 from None
    except grants.UnknownApplication as error:
        raise NinjaValidationError(
            [{"loc": ("body", "application"), "type": "invalid", "msg": str(error)}]
        ) from None
    except grants.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    return Status(201, _out(view))


@organizer_router.delete(
    "/organizers/{code}/application-grants/{application}",
    response={204: None, 403: ErrorResponse, 404: ErrorResponse},
    operation_id="remove_organizer_application_grant",
)
def remove_organizer_application_grant(
    request: HttpRequest, code: OrganizerCode, application: str
) -> Status[None]:
    """Stop a Partner Application from acting for the Organizer.
    ``application`` is its client_id. For an admin with two-factor
    authentication, verified or not.

    Matches already recorded stay. The application's next submission,
    correction, or void for the Organizer's Events is refused. An
    application the Organizer owns has no grant to remove: 404, as for
    an unknown one.

    A two-factor step older than a few minutes gets 403
    `reauthentication_required`: confirm your two-factor method again
    (`auth/2fa/reauthenticate` with a code, or
    `auth/webauthn/reauthenticate` with a passkey), then retry.
    """
    account = _mfa_account(request)
    require_step_up(request)
    organizer_id = _organizer_id(code)
    try:
        grants.remove_grant(organizer_id, application, actor=account)
    except grants.NotFound:
        raise Http404 from None
    return Status(204, None)
