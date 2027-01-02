"""The signed-in player's linked apps, at /api/v1/me/linked-apps (#77).

The connected apps page lists the apps the player linked through Log in
with OPEN and removes one, through ``apps.partners.linked_apps`` (ADR
0117):

- ``GET /me/linked-apps`` (``list_linked_apps``): each app's public id,
  ``client_id``, name, owner (an Organizer, with its OPEN Code and name,
  or a platform), scopes with their plain-language descriptions, when it
  was linked, and when it last got a token for the player. Oldest first.
- ``DELETE /me/linked-apps/{app}`` (``revoke_linked_app``): ends
  the app's tokens and codes for the player, forgets the player's
  consent, and removes the player's own platform link to it. 204. It takes
  the public id, and still the ``client_id``, for app versions from before
  the id (#944). Another Account's app, an app not linked to the player,
  and an unknown or malformed value are the same 404, which never repeats
  it.

Both take ``account_auth`` (the browser session with CSRF on the DELETE,
or the app client's session token). Each has a limit of its own, counted by
session (``LinkedAppsThrottle``, #944): a player can always see and remove
their apps, whatever used up the Account's other limits, and someone signed
in elsewhere cannot use this one up. Every answer is ``Cache-Control:
no-store``.
"""

import hashlib
from datetime import datetime

from django.conf import settings
from django.http import Http404, HttpRequest
from django.views.decorators.cache import never_cache
from ninja import Router, Schema, Status
from ninja.decorators import decorate_view

from apps.matches.api import request_account
from apps.partners import linked_apps
from apps.partners.linking_api import LinkOwnerOut, LinkScopeOut
from apps.partners.scopes import CONSENT_DESCRIPTIONS, Scope
from config.api_errors import ErrorResponse
from config.auth import account_auth, auth_session
from config.throttling import DAY, MINUTE, FixedWindowThrottle, Windows

linked_apps_router = Router(tags=["log in with open"], auth=account_auth)


class LinkedAppsThrottle(FixedWindowThrottle):
    """Per session of the signed-in Account, from
    ``API_LINKED_APPS_THROTTLE_PER_MINUTE`` and
    ``API_LINKED_APPS_THROTTLE_PER_DAY``. The list and the removal each have
    one, so listing never uses up the removals."""

    def bucket(self, request: HttpRequest) -> str | None:
        # Hashed: a session key signs in, so it never goes into a cache key.
        key = str(auth_session(request).session_key)
        return hashlib.sha256(key.encode()).hexdigest()

    def limits(self) -> Windows:
        return (
            ("minute", settings.API_LINKED_APPS_THROTTLE_PER_MINUTE, MINUTE),
            ("day", settings.API_LINKED_APPS_THROTTLE_PER_DAY, DAY),
        )


class LinkedAppOut(Schema):
    """An app the player linked through Log in with OPEN."""

    id: str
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
        id=item.id,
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
    throttle=LinkedAppsThrottle("linked_apps"),
)
@decorate_view(never_cache)
def list_linked_apps(request: HttpRequest) -> list[LinkedAppOut]:
    """The apps you linked to your OPEN account through Log in with OPEN,
    oldest first: who owns each, what it may see, when you linked it, and
    when it last got a token for you."""
    return [_out(item) for item in linked_apps.linked_apps(request_account(request))]


@linked_apps_router.delete(
    # A path: a client id, still taken, can be a web address (#943).
    "/linked-apps/{path:app}",
    response={204: None, 404: ErrorResponse},
    operation_id="revoke_linked_app",
    throttle=LinkedAppsThrottle("linked_app_removal"),
)
@decorate_view(never_cache)
def revoke_linked_app(request: HttpRequest, app: str) -> Status[None]:
    """Remove an app you linked, by the `id` the list gives it. Its tokens
    and codes for you stop working at once, your consent is forgotten, so it
    must ask you again, and its own player ID for you is removed. An app not
    linked to you, or an unknown id, is a 404. The app's client ID works
    too."""
    try:
        linked_apps.revoke_linked_app(request_account(request), app)
    except linked_apps.LinkedAppNotFound:
        raise Http404("Not found.") from None
    return Status(204, None)
