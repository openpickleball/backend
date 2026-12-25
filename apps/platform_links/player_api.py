"""The linked player, for a Log in with OPEN token (#75), on
``linked_player_router``, mounted at /api/v1/me.

A platform that a player linked through Log in with OPEN calls these
server to server with the player's access token (``PartnerAuth`` with
``profile:read``, or ``eligibility:read`` where named, and the
per-application ``partner_throttle``):

- ``GET /api/v1/me`` (``get_linked_player``): the player's OPEN Code and
  public profile URL, and nothing else.
- ``GET /api/v1/me/eligibility`` (``get_linked_player_eligibility``, with
  ``eligibility:read``): the player's OPEN Code, age, and gender
  division, to check event eligibility, whatever the player's OPEN
  privacy settings and for a player aged 13 to 17 too (#563, ADR 0132).
  The player's own token is the proof that they allowed it: never give
  either field to a client credentials token, whatever link exists.
- ``PUT /api/v1/me/platform-link`` (``set_platform_link``): the
  platform's own player ID for that player (owner's decision on #75,
  point 2: sent after the token exchange, never through the browser).
  It makes a confirmed ``oauth_linked`` link
  (``apps.platform_links.services.link_by_player_token``), which wins
  over an Organizer's link for the same ID to another Player (point 3).
  201 when made, 200 when the same link exists, 409
  ``platform_link_taken`` for another ID for the player or an ID linked
  to another player; nothing is written then.

A client credentials token has no player: 403 ``player_token_required``,
also for an Account with no Player or one OPEN does not share with
partners (birth year and month removed; a player aged 13 to 17 is
shared like an adult, ADR 0123), and, for
``set_platform_link``, a player who removed the app while the request
ran (#77), one answer that never says which
(``apps.partners.auth.PlayerTokenRequired``). No answer
repeats a submitted platform player ID but the 200 or 201 body, which
echoes the ID the platform sent for its own player.
"""

from datetime import date

from django.conf import settings
from django.http import HttpRequest
from django.views.decorators.cache import never_cache
from ninja import Field, Router, Schema, Status
from ninja.decorators import decorate_view

from apps.matches.submission_format import PlatformPlayerId
from apps.partners.auth import (
    PartnerAuth,
    PlayerTokenRequired,
    partner_application,
    token_account,
)
from apps.partners.scopes import Scope
from apps.platform_links import services
from apps.players.age import age_limit_date, age_on
from apps.players.models import Player
from apps.players.sharing import shared_with_partners
from config.api_errors import ErrorResponse
from config.conflicts import Conflict, ConflictCode, conflict_responses
from config.throttling import partner_throttle

linked_player_router = Router(tags=["log in with open"])

_PROFILE_AUTH = PartnerAuth(scopes=[Scope.PROFILE_READ])
_ELIGIBILITY_AUTH = PartnerAuth(scopes=[Scope.ELIGIBILITY_READ])

_PLAYER_TOKEN_REQUIRED = (
    "Code `player_token_required`: the access token was not issued for a"  # noqa: S105 - API document text
    " player through Log in with OPEN (a client credentials token), or"
    " OPEN does not share that player with partners. It never says which."
)
_FORBIDDEN_OPENAPI = {"responses": {403: {"description": _PLAYER_TOKEN_REQUIRED}}}
_LINK_TOKEN_REQUIRED = (
    "Code `player_token_required`: the access token was not issued for a"  # noqa: S105 - API document text
    " player through Log in with OPEN (a client credentials token), OPEN"
    " does not share that player with partners, or the player removed your"
    " application while the request ran. It never says which."
)
_LINK_FORBIDDEN_OPENAPI = {"responses": {403: {"description": _LINK_TOKEN_REQUIRED}}}


class LinkedPlayerOut(Schema):
    """The player who linked their OPEN account to your application."""

    player: str = Field(description="The player's OPEN Code.")
    profile_url: str = Field(description="The player's public profile page.")


class PlayerEligibilityOut(Schema):
    """What your application needs to check the linked player's event
    eligibility."""

    player: str = Field(description="The player's OPEN Code.")
    age: int = Field(
        description=(
            "The player's age in whole years, 13 or older. OPEN does not "
            "store the day of birth, so a player counts as born on the last "
            "day of their birth month. The age changes when that date begins "
            "at UTC-12 (12:00 UTC)."
        )
    )
    gender_division: str | None = Field(
        description=(
            "The player's gender division, mens or womens. Null when it is not known."
        )
    )


class PlatformLinkIn(Schema):
    """Your application's own player ID for the linked player."""

    platform_player_id: PlatformPlayerId


class PlatformLinkOut(Schema):
    """The link: the player's OPEN Code and your own ID for them."""

    player: str = Field(description="The player's OPEN Code.")
    platform_player_id: str


def _linked_player(
    request: HttpRequest, *fields: str, on: date | None = None
) -> Player:
    """The token's Player, when OPEN shares it with partners on ``on`` (the
    age limit date by default), else ``PlayerTokenRequired``. ``fields``
    names what to load beside the fields the sharing rule reads."""
    account = token_account(request)
    player = (
        Player.objects.select_related("account")
        .only("public_code", "birth_year", "birth_month", "account__is_active", *fields)
        .filter(account_id=account.pk)
        .first()
    )
    if player is None or not shared_with_partners(player, on):
        raise PlayerTokenRequired
    return player


@linked_player_router.get(
    "",
    response={200: LinkedPlayerOut, 403: ErrorResponse},
    auth=_PROFILE_AUTH,
    throttle=partner_throttle,
    operation_id="get_linked_player",
    openapi_extra=_FORBIDDEN_OPENAPI,
)
@decorate_view(never_cache)
def get_linked_player(request: HttpRequest) -> LinkedPlayerOut:
    """The player who linked their OPEN account to your application
    through Log in with OPEN: their OPEN Code and public profile URL, and
    nothing else. Needs a token the player issued, with `profile:read`.
    """
    player = _linked_player(request)
    return LinkedPlayerOut(
        player=player.public_code,
        profile_url=f"{settings.OPEN_PUBLIC_PROFILE_URL}{player.public_code}",
    )


@linked_player_router.get(
    "/eligibility",
    response={200: PlayerEligibilityOut, 403: ErrorResponse},
    auth=_ELIGIBILITY_AUTH,
    throttle=partner_throttle,
    operation_id="get_linked_player_eligibility",
    openapi_extra=_FORBIDDEN_OPENAPI,
)
@decorate_view(never_cache)
def get_linked_player_eligibility(request: HttpRequest) -> PlayerEligibilityOut:
    """The age and gender division of the player who linked their OPEN
    account to your application, to check which events they can enter.
    Needs a token the player issued, with `eligibility:read`.

    The player allows this on the consent page, so the answer does not
    depend on their OPEN privacy settings, and it covers players aged 13
    to 17. A player who linked without this scope is asked when you send
    them through Log in with OPEN again with it. A refresh never adds it.
    """
    # One date for the sharing rule and the age.
    today = age_limit_date()
    player = _linked_player(request, "gender_division", on=today)
    return PlayerEligibilityOut(
        player=player.public_code,
        age=age_on(player.birth_year, player.birth_month, today),
        gender_division=player.gender_division or None,
    )


@linked_player_router.put(
    "/platform-link",
    response={
        200: PlatformLinkOut,
        201: PlatformLinkOut,
        403: ErrorResponse,
        409: ErrorResponse,
    },
    auth=_PROFILE_AUTH,
    throttle=partner_throttle,
    operation_id="set_platform_link",
    openapi_extra=conflict_responses(
        ConflictCode.PLATFORM_LINK_TAKEN, extra=_LINK_FORBIDDEN_OPENAPI
    ),
)
@decorate_view(never_cache)
def set_platform_link(
    request: HttpRequest, payload: PlatformLinkIn
) -> Status[PlatformLinkOut]:
    """Link your own player ID to the player who linked their OPEN account
    to your application, with the token they issued (`profile:read`).
    Send it after the token exchange, from your server.

    201 when the link is made, 200 when this player already has it. A
    player has one ID per application, and an ID names one player: 409
    `platform_link_taken` for another ID for this player, or an ID
    another player linked; nothing changes then. The player's own link
    replaces an organizer's link for the same ID to another player in
    your match submissions and rating lookups, for every organizer.
    """
    account = token_account(request)
    try:
        link, created = services.link_by_player_token(
            partner_application(request),
            account,
            payload.platform_player_id,
            recheck_token=True,
        )
    except services.PlayerNotLinkable:
        raise PlayerTokenRequired from None
    except services.PlatformLinkTaken as error:
        raise Conflict(error.code, str(error)) from None
    body = PlatformLinkOut(
        player=link.player.public_code,
        platform_player_id=link.platform_player_id,
    )
    return Status(201 if created else 200, body)
