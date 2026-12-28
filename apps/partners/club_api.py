"""A Club's application grants (#556, ADR 0128), on ``club_router``,
mounted at /api/v1/clubs/ beside ``apps.clubs.club_api``'s router.

Through ``apps.partners.club_grants``:

- ``GET /clubs/{code}/application-grants``
  (``list_club_application_grants``): the Partner Applications the Club
  lets name it on direct matches, with each one's client_id, name, and
  status, suspended and revoked ones included.
- ``POST /clubs/{code}/application-grants`` (``grant_club_application``):
  grants an application with direct authority by its client_id.
- ``DELETE /clubs/{code}/application-grants/{application}``
  (``remove_club_application_grant``): removes a grant.

All three are for a Club admin. An Account without MFA gets 403
``mfa_required`` before any database lookup (ADR 0043), and a grant or
removal also needs a recent two-factor step (``require_step_up``, ADR
0057), still before any lookup, since it changes who may name the Club.
Anyone else, and an unknown or malformed Club code or grant, gets the
same 404. A client_id that cannot be granted, for any reason, gets one
fixed 422 on ``body.application`` that never repeats it; one the Club already
grants gets 409 ``already_granted``, and any grant while OPEN moderators have
the Club taken down gets 409 ``club_taken_down`` (#888).
"""

from django.http import Http404, HttpRequest
from ninja import Router, Status
from ninja.errors import ValidationError as NinjaValidationError

from apps.clubs.api import _mfa_admin
from apps.clubs.club_api import ClubCode
from apps.clubs.models import Club
from apps.partners import club_grants
from apps.partners.schemas import ApplicationGrantIn, ClubApplicationOut
from apps.public_ids.api import get_by_public_code
from config.api_errors import ErrorResponse
from config.auth import account_auth, require_step_up
from config.conflicts import Conflict, ConflictCode, conflict_responses
from config.throttling import account_throttle

club_router = Router(tags=["clubs"], auth=account_auth, throttle=account_throttle)


def _club_id(code: str) -> int:
    return int(get_by_public_code(Club.objects.only("pk"), code).pk)


def _out(view: club_grants.ClubApplicationView) -> ClubApplicationOut:
    return ClubApplicationOut(
        application=view.application,
        name=view.name,
        status=view.status,
        granted_at=view.granted_at,
    )


@club_router.get(
    "/{code}/application-grants",
    response={
        200: list[ClubApplicationOut],
        403: ErrorResponse,
        404: ErrorResponse,
    },
    operation_id="list_club_application_grants",
)
def list_club_application_grants(
    request: HttpRequest, code: ClubCode
) -> list[ClubApplicationOut]:
    """The Partner Applications the Club lets name it on matches they
    submit directly, with no Event, by client_id. For a Club admin with
    two-factor authentication.

    Suspended and revoked applications stay listed, so an admin can still
    remove their grant.
    """
    account = _mfa_admin(request)
    club_id = _club_id(code)
    try:
        views = club_grants.list_club_applications(club_id, actor=account)
    except club_grants.NotFound:
        raise Http404 from None
    return [_out(view) for view in views]


@club_router.post(
    "/{code}/application-grants",
    response={
        201: ClubApplicationOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="grant_club_application",
    openapi_extra=conflict_responses(
        ConflictCode.ALREADY_GRANTED, ConflictCode.CLUB_TAKEN_DOWN
    ),
)
def grant_club_application(
    request: HttpRequest, code: ClubCode, payload: ApplicationGrantIn
) -> Status[ClubApplicationOut]:
    """Let a Partner Application name the Club on matches it submits
    directly, with no Event, by its client_id. For a Club admin with
    two-factor authentication.

    The grant is permission to name the Club, nothing more: it does not
    confirm a match, and it does not cover a match with an Event, which
    needs the Club's grant to that Event's Organizer. Only an application
    OPEN approved to submit matches directly can be granted; any other
    client_id gets the same 422. 409 when the Club already grants it, or
    OPEN moderators took the Club down. The Club's other admins are told by email.

    A two-factor step older than a few minutes gets 403
    `reauthentication_required`: confirm your two-factor method again
    (`auth/2fa/reauthenticate` with a code, or
    `auth/webauthn/reauthenticate` with a passkey), then retry.
    """
    account = _mfa_admin(request)
    require_step_up(request)
    club_id = _club_id(code)
    try:
        view = club_grants.grant_club_application(
            club_id, payload.application, actor=account
        )
    except club_grants.NotFound:
        raise Http404 from None
    except club_grants.UnknownApplication as error:
        raise NinjaValidationError(
            [{"loc": ("body", "application"), "type": "invalid", "msg": str(error)}]
        ) from None
    except club_grants.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    return Status(201, _out(view))


@club_router.delete(
    "/{code}/application-grants/{application}",
    response={204: None, 403: ErrorResponse, 404: ErrorResponse},
    operation_id="remove_club_application_grant",
)
def remove_club_application_grant(
    request: HttpRequest, code: ClubCode, application: str
) -> Status[None]:
    """Stop letting a Partner Application name the Club. ``application``
    is its client_id. For a Club admin with two-factor authentication.

    Matches already recorded keep the Club. The application's next match
    that names the Club, and its correction of one that does, are
    refused. It may still void one, but only after its trial period and
    while OPEN approves it to submit matches directly. The Club's other
    admins are told by email. An application the Club does not grant
    gets the same 404 as an unknown one.

    A two-factor step older than a few minutes gets 403
    `reauthentication_required`: confirm your two-factor method again
    (`auth/2fa/reauthenticate` with a code, or
    `auth/webauthn/reauthenticate` with a passkey), then retry.
    """
    account = _mfa_admin(request)
    require_step_up(request)
    club_id = _club_id(code)
    try:
        club_grants.remove_club_grant(club_id, application, actor=account)
    except club_grants.NotFound:
        raise Http404 from None
    return Status(204, None)
