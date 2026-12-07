"""The Organizer's platform player ID links (#82), on
``organizer_router``, mounted at /api/v1/organizer/.

A member of a verified Organizer links a Partner Application's own player
ID to an OPEN Player, for an application that Organizer owns or granted,
then confirms the link. Only a confirmed link that no player's own Log
in with OPEN link (#75) superseded resolves a platform player ID in a
submission from that application for that Organizer's Events
(``apps.platform_links.services``; ADR 0083 records the decisions).
A member removes a link at any time. A Partner Application can do none
of this.

An Account without MFA gets 403 ``mfa_required`` before any database
lookup (ADR 0043), and the confirm needs a recent two-factor step
(``require_step_up``, ADR 0057), still before any lookup, since it gives
a link its effect. A non-member, a refused member, an unknown or
malformed Organizer code, and an unknown link all get the same 404.
Create answers an unknown application or Player with a fixed 422 on its
body field, and a link the Organizer already has for the application's
platform player ID or Player with 409 (another Organizer's links never
conflict). No message repeats a submitted value.
"""

from typing import TYPE_CHECKING, Annotated

from django.http import Http404, HttpRequest
from ninja import Query, Router, Status
from ninja.errors import ValidationError as NinjaValidationError

from apps.accounts.mfa import has_mfa
from apps.clubs.models import Organizer
from apps.matches.api import request_account
from apps.platform_links import services
from apps.platform_links.models import LinkSource
from apps.platform_links.schemas import (
    PlatformPlayerLinkConfirmIn,
    PlatformPlayerLinkIn,
    PlatformPlayerLinkOut,
    PlatformPlayerLinkRefIn,
)
from apps.public_ids.api import PublicCodePath, get_by_public_code
from apps.public_ids.codes import CodeType
from config.api_errors import ErrorResponse
from config.auth import MFARequired, account_auth, require_step_up
from config.conflicts import Conflict, ConflictCode, conflict_responses
from config.throttling import account_throttle

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

organizer_router = Router(
    tags=["platform player links"], auth=account_auth, throttle=account_throttle
)

OrganizerCode = Annotated[str, PublicCodePath(CodeType.ORGANIZER)]
PlayerCode = Annotated[str, PublicCodePath(CodeType.PLAYER)]


def _mfa_member(request: HttpRequest) -> "_User":
    """The signed-in Account, or 403 ``mfa_required`` without a method,
    before any database lookup."""
    account = request_account(request)
    if not has_mfa(account):
        raise MFARequired
    return account


def _organizer_id(code: str) -> int:
    return int(get_by_public_code(Organizer.objects.only("pk"), code).pk)


def _out(view: services.LinkView) -> PlatformPlayerLinkOut:
    return PlatformPlayerLinkOut(
        application=view.application,
        player=view.player,
        platform_player_id=view.platform_player_id,
        source=LinkSource(view.source),
        confirmed=view.confirmed_at is not None,
        confirmed_at=view.confirmed_at,
        created_at=view.created_at,
        superseded=view.superseded_at is not None,
    )


def _view(link: services.PlatformPlayerLink) -> services.LinkView:
    return services.LinkView(
        application=link.application.client_id,
        player=link.player.public_code,
        platform_player_id=link.platform_player_id,
        source=link.source,
        confirmed_at=link.confirmed_at,
        created_at=link.created_at,
        superseded_at=link.superseded_at,
    )


def _invalid(field: str, message: str) -> NinjaValidationError:
    return NinjaValidationError(
        [{"loc": ("body", field), "type": "invalid", "msg": message}]
    )


@organizer_router.get(
    "/organizers/{code}/platform-player-links",
    response={200: list[PlatformPlayerLinkOut], 403: ErrorResponse, 404: ErrorResponse},
    operation_id="list_platform_player_links",
)
def list_platform_player_links(
    request: HttpRequest, code: OrganizerCode
) -> list[PlatformPlayerLinkOut]:
    """The Organizer's platform player ID links, oldest first.

    For a member (either role) with two-factor authentication.
    """
    account = _mfa_member(request)
    organizer_id = _organizer_id(code)
    try:
        views = services.list_links(account, organizer_id)
    except services.NotFound:
        raise Http404 from None
    return [_out(view) for view in views]


@organizer_router.post(
    "/organizers/{code}/platform-player-links",
    response={
        201: PlatformPlayerLinkOut,
        403: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="create_platform_player_link",
    openapi_extra=conflict_responses(ConflictCode.LINK_EXISTS),
)
def create_platform_player_link(
    request: HttpRequest, code: OrganizerCode, payload: PlatformPlayerLinkIn
) -> Status[PlatformPlayerLinkOut]:
    """Link an application's own player ID to an OPEN Player, unconfirmed.

    For a member (either role) of a verified Organizer, with two-factor
    authentication, for an application the Organizer owns or granted. The
    link counts only once confirmed. 409 when this Organizer already
    links this platform player ID or this Player for the application.
    """
    account = _mfa_member(request)
    organizer_id = _organizer_id(code)
    try:
        link = services.create_link(
            account,
            organizer_id,
            client_id=payload.application,
            platform_player_id=payload.platform_player_id,
            player_code=payload.player,
        )
    except services.NotFound:
        raise Http404 from None
    except services.UnknownApplication as error:
        raise _invalid("application", str(error)) from None
    except services.UnknownPlayer as error:
        raise _invalid("player", str(error)) from None
    except services.Conflict as error:
        raise Conflict(error.code, str(error)) from None
    return Status(201, _out(_view(link)))


@organizer_router.post(
    "/organizers/{code}/platform-player-links/{player}/confirm",
    response={200: PlatformPlayerLinkOut, 403: ErrorResponse, 404: ErrorResponse},
    operation_id="confirm_platform_player_link",
)
def confirm_platform_player_link(
    request: HttpRequest,
    code: OrganizerCode,
    player: PlayerCode,
    payload: PlatformPlayerLinkConfirmIn,
) -> PlatformPlayerLinkOut:
    """Confirm the Organizer's link for the application and Player, so it
    resolves in submissions for the Organizer's Events. A superseded link
    (the player linked that ID to their own Account through Log in with
    OPEN) never resolves, confirmed or not.

    The body names the platform player ID you checked: a link with
    another ID gets 404, so a link removed and made again meanwhile is
    never confirmed by mistake. By the same rule as create. Confirming a
    confirmed link changes nothing. A two-factor step older than a few minutes gets 403
    `reauthentication_required`: confirm your two-factor method again,
    then retry.
    """
    account = _mfa_member(request)
    require_step_up(request)
    organizer_id = _organizer_id(code)
    try:
        link = services.confirm_link(
            account,
            organizer_id,
            client_id=payload.application,
            player_code=player,
            platform_player_id=payload.platform_player_id,
        )
    except services.NotFound:
        raise Http404 from None
    return _out(_view(link))


@organizer_router.delete(
    "/organizers/{code}/platform-player-links/{player}",
    response={204: None, 403: ErrorResponse, 404: ErrorResponse},
    operation_id="remove_platform_player_link",
)
def remove_platform_player_link(
    request: HttpRequest,
    code: OrganizerCode,
    player: PlayerCode,
    filters: Query[PlatformPlayerLinkRefIn],
) -> Status[None]:
    """Remove the Organizer's link for the application (``application``,
    its client_id) and Player. Past matches do not change.

    For a member (either role) with two-factor authentication, verified or
    not.
    """
    account = _mfa_member(request)
    organizer_id = _organizer_id(code)
    try:
        services.remove_link(
            account,
            organizer_id,
            client_id=filters.application,
            player_code=player,
        )
    except services.NotFound:
        raise Http404 from None
    return Status(204, None)
