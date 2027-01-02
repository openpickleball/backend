"""The Log in with OPEN consent API, at /api/v1/me/link-requests (#75, #76).

The PWA's consent page (``OAUTH_CONSENT_URL``) gets a pending request's
handle from ``/oauth/authorize/`` and answers it here, through
``apps.partners.linking``:

- ``GET /me/link-requests/{handle}`` (``get_link_request``): what the
  player is asked to approve: the application's name, who owns it (an
  Organizer, with its OPEN Code and name, or a platform), whether it is an
  AI assistant and the address the browser goes back to (#943), each scope
  with its plain-language description, and when the request ends.
- ``POST .../{handle}/approve`` (``approve_link_request``): issues the
  authorization code and returns the URL to send the browser to. It also
  stores the player's consent to the application (a Link Consent, ADR
  0116), so later requests from the application for scopes the player
  has allowed it get their code at ``/oauth/authorize/`` without this
  page, until the player removes the app (``/me/linked-apps``, #77), the
  application is suspended or revoked, or a moderator withdraws its
  linking approval. An AI assistant gets this page every time. A
  player aged 13 to 17 approves like an adult (ADR 0123). A player whose
  birth year and month were removed, and an Account with no Player, get
  403 ``link_not_allowed`` (fixed text, never sent to the platform); the
  request stays, so the player can deny it.
- ``POST .../{handle}/deny`` (``deny_link_request``): returns the URL
  with ``error=access_denied``.

Approve and deny each work once. Another Account's, an expired, an
unknown, and a malformed handle are the same 404, which never repeats the
handle. Only the browser session signs these in (``SessionAuth``: CSRF on
the POSTs, two-factor, agreements), never the app client's
``X-Session-Token``, so only the PWA on OPEN's own origin answers a
request. The router takes the Account throttle. Every answer is
``Cache-Control: no-store``.
"""

from datetime import datetime
from typing import Annotated, Literal

from django.http import Http404, HttpRequest
from django.views.decorators.cache import never_cache
from ninja import Path, Router, Schema
from ninja.decorators import decorate_view
from pydantic import WithJsonSchema

from apps.matches.api import request_account
from apps.partners import linking
from apps.partners.scopes import CONSENT_DESCRIPTIONS, Scope
from config.api_errors import ErrorResponse
from config.auth import SessionAuth
from config.throttling import account_throttle

# The browser session only: the consent page is served from OPEN's own
# origin, and the app client's session token must not answer a request.
browser_auth = [SessionAuth()]

# The handle's shape, shown in the OpenAPI document only: ninja would
# answer a malformed handle with a 422, and every handle that finds
# nothing, malformed ones included, gets the same 404 (``is_handle``).
Handle = Annotated[
    str,
    Path(description="The consent handle from the consent page's URL."),
    WithJsonSchema(
        {
            "type": "string",
            "minLength": 43,
            "maxLength": 43,
            "pattern": "^[A-Za-z0-9_-]+$",
            "description": "The consent handle from the consent page's URL.",
        }
    ),
]

link_router = Router(
    tags=["log in with open"], auth=browser_auth, throttle=account_throttle
)


class LinkScopeOut(Schema):
    """One scope the application asks for, with what it lets it see."""

    scope: str
    description: str


class LinkOwnerOut(Schema):
    """Who owns the application: an Organizer, by OPEN Code and name, or
    a platform (both null)."""

    kind: Literal["organizer", "platform"]
    organizer: str | None
    name: str | None


class LinkRequestOut(Schema):
    """A pending Log in with OPEN request, as the consent page shows it.

    - ``is_assistant``: whether the application is an AI assistant, which
      reads for the player in its own conversations.
    - ``redirect_uri``: the application's address that the browser goes back
      to, one of those registered for it.
    """

    application: str
    is_assistant: bool
    redirect_uri: str
    owner: LinkOwnerOut
    scopes: list[LinkScopeOut]
    expires_at: datetime


class LinkRedirectOut(Schema):
    """Where to send the browser: the application's redirect URI with the
    authorization code or an OAuth error, the ``state``, and ``iss``."""

    redirect_to: str


def _not_found() -> Http404:
    return Http404("Not found.")


@link_router.get(
    "/link-requests/{handle}",
    response={200: LinkRequestOut, 404: ErrorResponse},
    operation_id="get_link_request",
)
@decorate_view(never_cache)
def get_link_request(request: HttpRequest, handle: Handle) -> LinkRequestOut:
    """A pending Log in with OPEN request of yours, by its handle: the
    application and its owner, whether it is an AI assistant, the address
    your browser goes back to, and the scopes it asks for. Another
    Account's, an expired, or an unknown handle is a 404."""
    link = linking.live_link_request(request_account(request), handle)
    if link is None:
        raise _not_found()
    application = link.application
    organizer = application.organizer
    owner = (
        LinkOwnerOut(kind="platform", organizer=None, name=None)
        if organizer is None
        else LinkOwnerOut(
            kind="organizer", organizer=organizer.public_code, name=organizer.name
        )
    )
    return LinkRequestOut(
        application=application.name,
        is_assistant=application.is_assistant,
        redirect_uri=link.redirect_uri,
        owner=owner,
        scopes=[
            LinkScopeOut(scope=name, description=CONSENT_DESCRIPTIONS[Scope(name)])
            for name in sorted(link.scope.split())
        ],
        expires_at=link.expires_at,
    )


@link_router.post(
    "/link-requests/{handle}/approve",
    response={200: LinkRedirectOut, 403: ErrorResponse, 404: ErrorResponse},
    operation_id="approve_link_request",
)
@decorate_view(never_cache)
def approve_link_request(request: HttpRequest, handle: Handle) -> LinkRedirectOut:
    """Approve a pending Log in with OPEN request of yours. Returns the URL
    to send the browser to, with the authorization code. Also stores your
    consent to the app, so its later requests for scopes you have allowed
    it skip this page; an AI assistant asks every time. An Account without
    a Player, or whose player profile cannot be shared with partners, gets
    403 ``link_not_allowed`` and may deny instead. Works once; then, or for
    another Account's, an expired, or an unknown handle, a 404."""
    try:
        redirect_to = linking.approve_link_request(
            request, request_account(request), handle
        )
    except linking.LinkRequestNotFound:
        raise _not_found() from None
    return LinkRedirectOut(redirect_to=redirect_to)


@link_router.post(
    "/link-requests/{handle}/deny",
    response={200: LinkRedirectOut, 404: ErrorResponse},
    operation_id="deny_link_request",
)
@decorate_view(never_cache)
def deny_link_request(request: HttpRequest, handle: Handle) -> LinkRedirectOut:
    """Deny a pending Log in with OPEN request of yours. Returns the URL to
    send the browser to, with ``error=access_denied``. Works once; then,
    or for another Account's, an expired, or an unknown handle, a 404."""
    try:
        redirect_to = linking.deny_link_request(
            request, request_account(request), handle
        )
    except linking.LinkRequestNotFound:
        raise _not_found() from None
    return LinkRedirectOut(redirect_to=redirect_to)
