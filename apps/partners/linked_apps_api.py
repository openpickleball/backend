"""The signed-in player's linked apps, at /api/v1/me/linked-apps (#77).

The connected apps page lists the apps the player linked through Log in
with OPEN and removes one, through ``apps.partners.linked_apps`` (ADR
0117):

- ``GET /me/linked-apps`` (``list_linked_apps``): each app's
  ``client_id``, name, owner (an Organizer, with its OPEN Code and name,
  or a platform), scopes with their plain-language descriptions, when it
  was linked, and when it last got a token for the player. Oldest first.
- ``DELETE /me/linked-apps/{client_id}`` (``revoke_linked_app``): ends
  the app's tokens and codes for the player, forgets the player's
  consent, and removes the player's own platform link to it. 204.
  Another Account's app, an app not linked to the player, and an unknown
  or malformed ``client_id`` are the same 404, which never repeats it.

Both take ``account_auth`` (the browser session with CSRF on the DELETE,
or the app client's session token) and the Account throttle. Every
answer is ``Cache-Control: no-store``.
"""

from datetime import datetime

from django.http import Http404, HttpRequest
from django.views.decorators.cache import never_cache
from ninja import Router, Schema, Status
from ninja.decorators import decorate_view

from apps.matches.api import request_account
from apps.partners import linked_apps
from apps.partners.linking_api import LinkOwnerOut, LinkScopeOut
from apps.partners.scopes import CONSENT_DESCRIPTIONS, Scope
from config.api_errors import ErrorResponse
from config.auth import account_auth
from config.throttling import account_throttle

linked_apps_router = Router(
    tags=["log in with open"], auth=account_auth, throttle=account_throttle
)


class LinkedAppOut(Schema):
    """An app the player linked through Log in with OPEN."""

    application: str
    name: str
    owner: LinkOwnerOut
    scopes: list[LinkScopeOut]
    linked_at: datetime
    last_used_at: datetime | None


# For a stored scope with no consent text; a player's token holds only
# scopes that have one, so this should never show.
UNKNOWN_SCOPE_DESCRIPTION = "Another permission OPEN gave this app."


def _description(name: str) -> str:
    """The plain-language description of a scope, or a fixed one for a
    scope that has none."""
    try:
        return CONSENT_DESCRIPTIONS[Scope(name)]
    except (KeyError, ValueError):
        return UNKNOWN_SCOPE_DESCRIPTION


def _out(item: linked_apps.LinkedApp) -> LinkedAppOut:
    owner = (
        LinkOwnerOut(kind="platform", organizer=None, name=None)
        if item.owner_organizer is None
        else LinkOwnerOut(
            kind="organizer", organizer=item.owner_organizer, name=item.owner_name
        )
    )
    return LinkedAppOut(
        application=item.application,
        name=item.name,
        owner=owner,
        scopes=[
            LinkScopeOut(scope=name, description=_description(name))
            for name in item.scopes
        ],
        linked_at=item.linked_at,
        last_used_at=item.last_used_at,
    )


@linked_apps_router.get(
    "/linked-apps",
    response=list[LinkedAppOut],
    operation_id="list_linked_apps",
)
@decorate_view(never_cache)
def list_linked_apps(request: HttpRequest) -> list[LinkedAppOut]:
    """The apps you linked to your OPEN account through Log in with OPEN,
    oldest first: who owns each, what it may see, when you linked it, and
    when it last got a token for you."""
    return [_out(item) for item in linked_apps.linked_apps(request_account(request))]


@linked_apps_router.delete(
    # A path: an AI assistant's client id can be a web address (#943).
    "/linked-apps/{path:client_id}",
    response={204: None, 404: ErrorResponse},
    operation_id="revoke_linked_app",
)
@decorate_view(never_cache)
def revoke_linked_app(request: HttpRequest, client_id: str) -> Status[None]:
    """Remove an app you linked. Its tokens and codes for you stop working
    at once, your consent is forgotten, so it must ask you again, and its
    own player ID for you is removed. An app not linked to you, or an
    unknown client ID, is a 404."""
    try:
        linked_apps.revoke_linked_app(request_account(request), client_id)
    except linked_apps.LinkedAppNotFound:
        raise Http404("Not found.") from None
    return Status(204, None)
