"""The API reference page and the OpenAPI document it reads (#578, ADR 0129).

`/api/v1/docs` is the front door of the partner API. This module holds
what the page and the document say about themselves: the description
with its links, the contact and license, the tags in the order the page
shows them, the server a copied example calls, and the Swagger UI
settings. It also serves the document itself, built once per process
and cached by HTTP, since it changes only on deploy.

It imports nothing from `apps`, so `config.api` and the allauth page's
template tag (`apps/openapi/templatetags/openapi_docs.py`) can both use it.
"""

import hashlib
from functools import partial
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from django.conf import settings
from django.core.signals import setting_changed
from django.dispatch import receiver
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.http.request import split_domain_port
from django.shortcuts import render
from django.utils.cache import get_conditional_response, patch_cache_control
from django.views.decorators.http import require_safe
from ninja.openapi.docs import DocsBase
from ninja.responses import Response

if TYPE_CHECKING:
    from ninja import NinjaAPI

# The production API's origin. The committed `openapi/openapi.json` always
# names it as the server, whatever BACKEND_URL the export ran with.
PUBLISHED_API_ORIGIN = "https://api.openpb.org"

# Seconds a client or the edge may reuse the document before asking again.
DOCUMENT_MAX_AGE = 300

# The last sentence of every tag whose operations serve the OPEN app, not
# partners. A few of them also take the token of OPEN's own MCP server (#946),
# which their security entry names.
APP_ONLY = (
    "Used by the OPEN app. Not part of the partner contract; may change without notice."
)

_PARTNER_DOCS = "https://partner.openpb.org/"
_VERSIONING = (
    "https://github.com/openpickleball/backend/blob/main/docs/adr/"
    "0121-partner-api-versioning-and-deprecation.md"
)
_SECURITY = "https://github.com/openpickleball/.github/blob/main/SECURITY.md"

API_DESCRIPTION = f"""\
The free and open API of OPEN, the Open Pickleball Evaluation Network.

**Start here.** Connect your app with the \
[quick start](https://partner.openpb.org/guides/quick-start/). To send \
matches, follow the \
[integration steps](https://partner.openpb.org/guides/integration/#the-steps). \
The [partner docs]({_PARTNER_DOCS}) have the rest. \
Every error code a partner can get is in the \
[error code reference](https://partner.openpb.org/error-codes/).

**No OPEN rating is live yet.** Every rating this API serves carries \
`demonstration: true`: it is not final and can change. The OPEN standard \
requires any app that shows an OPEN rating to show its reliability next to it.

**The partner contract** is the operations that accept PartnerAuth, with \
the /oauth/ endpoints (/oauth/token/, /oauth/authorize/, and \
/oauth/revoke_token/), the error codes, the match submission format, the \
webhook events, and the rating card's /embed/v2/ addresses and \
`open-rating-card` tag with its attributes. From the release the policy names, a breaking change to it is \
announced at least six months ahead, except a security or privacy fix \
([versioning and deprecation policy]({_VERSIONING})). The contract can be \
stable while the ratings are not final: a change to the numbers is not a \
change to the contract. The other operations serve the OPEN app and may \
change without notice; their tags say so. OPEN's own MCP server may call the \
few that accept AssistantApiAuth.

**Try it out** sends only GET requests on api.openpb.org, since every \
request reaches real records, so the POST rating lookup and every write \
can be tried only in the [partner sandbox](https://partner.openpb.org/guides/sandbox/), \
which runs on your own computer and sends every method.

**Authorize.** Get an access token from POST /oauth/token/ (see PartnerAuth \
under Authorize), choose Authorize, and paste only the token. The page keeps \
it in memory, never in storage.

Service status: [status.openpb.org](https://status.openpb.org/). Account \
sign-up, login, and email verification have their own \
[account API reference](https://api.openpb.org/_allauth/openapi.html). Report \
a security problem as the [security policy]({_SECURITY}) says, never in a \
public issue.
"""

API_CONTACT = {
    "name": "OPEN",
    "url": "https://github.com/openpickleball/.github/blob/main/SUPPORT.md",
}

# The specification is Apache-2.0 (CLAUDE.md, License).
API_LICENSE = {
    "name": "Apache-2.0",
    "url": "https://www.apache.org/licenses/LICENSE-2.0",
}


def _app_only(summary: str) -> str:
    return f"{summary} {APP_ONLY}"


# Every tag the document uses, in the order the page shows them: the
# partner contract first, then the public probes, then the OPEN app's.
API_TAGS: list[dict[str, str]] = [
    {
        "name": "partner",
        "description": (
            "The partner contract (ADR 0121): submit, correct, void, and read "
            "the application's own matches, read shared players' ratings, make "
            "rating card addresses, list the Organizers it acts for, and "
            "register its webhook endpoints. Every operation takes PartnerAuth."
        ),
    },
    {
        "name": "log in with open",
        "description": (
            "Log in with OPEN. GET /api/v1/me, GET /api/v1/me/eligibility, and "
            "PUT /api/v1/me/platform-link take PartnerAuth and are part of the "
            "partner contract; the link request and linked app operations "
            "serve the OPEN app's consent and settings screens and are not."
        ),
    },
    {
        "name": "status",
        "description": (
            "The public status of ratings, email, and webhooks, and the "
            "network stats. No sign-in; not part of the partner contract."
        ),
    },
    {
        "name": "health",
        "description": (
            "Liveness and readiness probes for the hosting platform. No "
            "sign-in; not part of the partner contract."
        ),
    },
    {
        "name": "ratings",
        "description": _app_only(
            "A player's ratings, peak ratings, rating history, stats, and "
            "records, and the signed-in player's match prediction, what a "
            "finished score would do to their own rating, and results "
            "against what their rating predicted, for a signed-in Account "
            "(partners read ratings under partner)."
        ),
    },
    {
        "name": "insights",
        "description": _app_only(
            "The signed-in player's own matches per day, for an activity "
            "calendar, their summary of close games, comebacks, deciding "
            "games, points, streaks, and variety of play, their recap of one "
            "calendar year, one month, or one event, the milestones they reached, their record "
            "against the opponents they met most, their upsets, best wins, and "
            "results by rating gap, their matches by the other team's rating at "
            "the time, where their rating stands in their age group and in their "
            "division, how the engine's predictions turned out in the published "
            "evaluation and in OPEN's own matches, weekly charts of how ratings are spread "
            "and of the matches played across OPEN, and monthly charts of "
            "the ratings by age and by division."
        ),
    },
    {
        "name": "rankings",
        "description": _app_only(
            "Player rankings by official rating, for a signed-in Account."
        ),
    },
    {
        "name": "players",
        "description": _app_only(
            "Player profiles, pictures, match history, and search, and the "
            "signed-in Account's own Player."
        ),
    },
    {
        "name": "matches",
        "description": _app_only(
            "Match submission, confirmation, disputes, corrections, and holds, "
            "the signed-in Account's matches, and an Organizer's Event matches "
            "and CSV results files."
        ),
    },
    {
        "name": "organizers",
        "description": _app_only(
            "An Account's Organizers, members, invites, and verification "
            "requests, a player's report of an Organizer, and the public "
            "Organizer listing."
        ),
    },
    {
        "name": "events",
        "description": _app_only("An Organizer's Events, and the Events at a Club."),
    },
    {
        "name": "clubs",
        "description": _app_only(
            "Clubs, their pictures, members, rankings, and matches, joining and leaving "
            "one, their admins and invites, the Organizers and partner applications they "
            "grant, and reports of a Club or its picture."
        ),
    },
    {
        "name": "platform player links",
        "description": _app_only(
            "An Organizer's links between platform player IDs and OPEN players."
        ),
    },
    {
        "name": "partner applications",
        "description": _app_only(
            "An Account's own Partner Applications and client secrets, and an "
            "Organizer's grants to applications."
        ),
    },
    {
        "name": "notifications",
        "description": _app_only(
            "In-app notifications, web push subscriptions, and the push config."
        ),
    },
    {
        "name": "data export",
        "description": _app_only("The signed-in Account's data export."),
    },
    {
        "name": "accounts",
        "description": _app_only(
            "The signed-in Account, its agreements, and Account deletion."
        ),
    },
]


def api_servers(origin: str) -> list[dict[str, str]]:
    """The document's `servers`: the given origin, or none when it is empty."""
    return [{"url": origin}] if origin else []


def swagger_settings(url: str) -> dict[str, Any]:
    """Swagger UI's settings for a page that reads the document at ``url``.

    Try it out sends only GET requests unless DEBUG or the sandbox is on,
    since on production every request reaches real records. Never set
    ``persistAuthorization``: it keeps the pasted token in localStorage.
    """
    result: dict[str, Any] = {
        "layout": "BaseLayout",
        "deepLinking": True,
        "url": url,
        "docExpansion": "none",
        "filter": True,
        "displayRequestDuration": True,
        "defaultModelsExpandDepth": -1,
        "tryItOutEnabled": False,
    }
    if not (settings.DEBUG or settings.OPEN_SANDBOX):
        result["supportedSubmitMethods"] = ["get"]
    return result


# Ports dropped from either host before comparing: a tunnel or proxy
# may name the default port of a scheme other than the one Django sees.
_DEFAULT_PORTS = ("80", "443")


def _host(netloc: str) -> str:
    """A host and port as one string, compared like the same host.

    Lowercased, a trailing dot dropped, and a port of 80 or 443 dropped on
    either side by one rule, so `API.example.org.:443` is `api.example.org`.
    """
    domain, port = split_domain_port(netloc)
    if not domain:
        # split_domain_port gives "" for a malformed value; keep it unequal.
        return netloc
    return domain if port in ("", *_DEFAULT_PORTS) else f"{domain}:{port}"


class OpenSwagger(DocsBase):
    """django-ninja's bundled Swagger UI, in OPEN's template and settings.

    The page runs only on the host its document names: with BACKEND_URL
    set, a request on another host (production routes /api/ on the app
    host to Django too) is redirected to the same path there, or Try it out
    would send its requests cross-origin and `connect-src 'self'` would
    block them. Only the host is compared: with DEBUG on, a request that
    reached a local TLS tunnel over https reads as http, and redirecting it
    would send it back to the same URL forever.
    """

    template = "openapi/swagger.html"

    def render_page(
        self, request: HttpRequest, api: "NinjaAPI", **kwargs: Any
    ) -> HttpResponse:
        origin: str = settings.BACKEND_URL
        if origin and _host(request.get_host()) != _host(urlsplit(origin).netloc):
            target = origin + request.get_full_path()
            # A general guard: never redirect a request to its own URL.
            if target != request.build_absolute_uri():
                return HttpResponseRedirect(target)
        auth = api.auth if isinstance(api.auth, list | tuple) else []
        context = {
            "document_url": self.get_openapi_url(api, kwargs),
            "add_csrf": any(getattr(each, "csrf", False) for each in auth),
        }
        return render(request, self.template, context)


# The rendered document and its ETag, by API namespace and root path.
_documents: dict[tuple[str, str], tuple[bytes, str, str]] = {}


def clear_document_cache() -> None:
    """Forget every built document, so the next request builds it again."""
    _documents.clear()


@receiver(setting_changed)
def _clear_on_setting_change(**kwargs: Any) -> None:
    # Tests change settings the document reads (BACKEND_URL, DEBUG's
    # cookie name); a deploy restarts the process.
    clear_document_cache()


def _document(api: "NinjaAPI", path_params: dict[str, Any]) -> tuple[bytes, str, str]:
    key = (api.urls_namespace, api.get_root_path(path_params))
    cached = _documents.get(key)
    if cached is None:
        # The same body and type django-ninja's own view renders.
        rendered = Response(api.get_openapi_schema(path_params=path_params))
        body = rendered.content
        etag = '"' + hashlib.sha256(body).hexdigest() + '"'
        cached = (body, rendered["Content-Type"], etag)
        _documents[key] = cached
    return cached


@require_safe
def openapi_json(request: HttpRequest, api: "NinjaAPI", **kwargs: Any) -> HttpResponse:
    """The OpenAPI document, the same bytes for every caller.

    Built once per process. A strong ETag and a public Cache-Control let
    browsers and the edge reuse it, and a matching If-None-Match gets a
    304. The body depends on nothing in the request but the path, so it
    never differs by session or cookie. Middleware may still add a cookie
    (the session lifetime refresh, an expired session cookie); then
    ``config.cookie_cache`` makes the response private.
    """
    body, content_type, etag = _document(api, kwargs)
    response = HttpResponse(body, content_type=content_type)
    response["ETag"] = etag
    patch_cache_control(response, public=True, max_age=DOCUMENT_MAX_AGE)
    conditional = get_conditional_response(request, etag=etag, response=response)
    return conditional or response


def bind_openapi_json(api: "NinjaAPI") -> Any:
    """``openapi_json`` for one API, as ninja binds its own view."""
    return partial(openapi_json, api=api)
