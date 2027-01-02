"""The OPEN HTTP API: the single django-ninja instance, mounted at /api/v1/.

`config/urls.py` mounts `api` once. The OpenAPI document is served at
/api/v1/openapi.json and the interactive docs at /api/v1/docs. The health
router (`config/health.py`) is mounted at /api/v1/health/, the signed-in
Account at /api/v1/accounts/, match submission, reading one match,
confirmation, dispute, a player's dispute withdrawal and correction of a
self-reported match, and the Organizer's dispute resolution and
correction at /api/v1/matches/, a player's match history and player
search (/api/v1/players/search), a player's profile, the rating lookup
(/api/v1/players/{code}/ratings), a player's peak ratings
(/api/v1/players/{code}/peak-ratings), a player's rating history
(/api/v1/players/{code}/rating-history), a player's stats
(/api/v1/players/{code}/stats), and the signed-in player's results
against what their rating predicted
(/api/v1/players/{code}/stats/performance, #55) at /api/v1/players/, and at
/api/v1/me/ the matches awaiting the signed-in player's confirmation, the
disputed matches of the signed-in Account's verified Organizers' Events,
and the signed-in Account's own Player, at /api/v1/organizer/events
the Events of the signed-in Account's Organizers (list, create, change,
delete), at /api/v1/organizer/ the CSV results upload
(/api/v1/organizer/events/{code}/results-files), its preview
(/api/v1/organizer/events/{code}/results-files/preview), and its report
(/api/v1/organizer/results-files/{code}) and the signed-in Account's own
Organizer memberships (/api/v1/organizer/organizers), and at
/api/v1/organizers/ a report of a verified Organizer to OPEN Moderators
(/api/v1/organizers/{code}/reports), and at /api/v1/clubs Club
self-service (`apps.clubs.club_api.club_router`, #230): creating and
reading a Club, reporting one to OPEN Moderators (#888), its profile, admins, invites,
and Club Organizer Grants, the Club's application grants
(`apps.partners.club_api.club_router`, #556), the Club's Events
(`apps.events.club_api.club_events_router`, #260), and joining a Club and
its member list (`apps.players.club_api.club_router`, #884), the
Club's ranking of its members (`apps.ratings.club_api.club_router`, #886), and
its matches (`apps.matches.club_api.club_router`, #887). The
public rating status (`apps.ratings.api.status_router`, #140) is at
/api/v1/status/ratings, and the public email and webhook status
(`config.status.status_router`, #605) at /api/v1/status/email and
/api/v1/status/webhooks, and the public network stats
(`apps.network.api.router`, #580) at /api/v1/status/network, all with no
sign-in. Player rankings
(`apps.ratings.api.rankings_router`, #259) are at /api/v1/rankings.
A Partner Application's rating card addresses (`apps.embed.api.router`,
#717, ADR 0149) are at /api/v1/rating-cards, with `PartnerAuth`.
A Partner Application's match submission and reads of its own
submissions (`apps.matches.api.partner_router`, #32) are at
/api/v1/partner/matches, its correction and void of one of them (#33)
at /api/v1/partner/matches/{code}, and its rating reads
(`apps.ratings.api.partner_router`, #83) at /api/v1/partner/ratings and
/api/v1/partner/players/{code}/ratings and .../rating-history, and the
Organizers it acts for (`apps.partners.api.partner_router`, #231) at
/api/v1/partner/organizers, the Clubs that grant it (#654) at
/api/v1/partner/clubs, and its webhook endpoints
(`apps.webhooks.api.partner_router`, #84) at /api/v1/partner/webhooks.
An Organizer's Partner Applications and its
Organizer Application Grants (`apps.partners.organizer_api.organizer_router`,
#231) are at /api/v1/organizer/organizers/{code}/partner-applications
and .../application-grants.

Adding an app's endpoints (usually one router per app):

1. In `apps/<app>/api.py`, define the app's router and its operations:

       from ninja import Router

       router = Router(tags=["<app>"])

       @router.get("/", response=list[ThingOut], operation_id="list_things")
       def list_things(request: HttpRequest) -> ...: ...

2. In this module, mount it under a prefix:

       from apps.<app>.api import router as <app>_router

       api.add_router("<prefix>/", <app>_router)

A new operation takes the app's session or a partner's token. Only the reads
in ``apps.partners.assistant_auth.ASSISTANT_OPERATIONS`` also take an AI
assistant's API token (#946, ADR 0192). The last lines of this module raise when
any other one does, so the API does not load.

The signed-in Account's notifications and push subscriptions
(`apps.notifications.api.me_router`, #369) are at /api/v1/me/, and the
push config (`apps.notifications.api.push_router`) at /api/v1/push/.
The signed-in Account's own Partner Applications
(`apps.partners.api.me_router`, #430: registration, its list and one
application, and the production access request) are at
/api/v1/me/partner-applications. The Log in with OPEN consent API
(`apps.partners.linking_api.link_router`, #75: a pending request, its
approval, and its denial) is at /api/v1/me/link-requests, signed in by
the browser session only. The signed-in player's linked apps
(`apps.partners.linked_apps_api.linked_apps_router`, #77: the list and
removing one) are at /api/v1/me/linked-apps. The linked player for a
platform's Log in with
OPEN token (`apps.platform_links.player_api.linked_player_router`, #75)
is at /api/v1/me, /api/v1/me/eligibility (#563), and
/api/v1/me/platform-link, with `PartnerAuth`. The signed-in player's
match prediction (`apps.ratings.api.me_router`, #261) is at
/api/v1/me/match-prediction, what a finished score would do to their own
rating (#736) at /api/v1/me/rating-simulation, their matches per day
(`apps.insights.api.me_router`, #726) at /api/v1/me/insights/activity,
their insights summary (#725) at /api/v1/me/insights/summary, their
season recap (#737) at /api/v1/me/insights/recap, their month and event
recaps (#782) at /api/v1/me/insights/recap/month and
/api/v1/me/insights/recap/events/{code}, their milestones (#785) at
/api/v1/me/insights/milestones, the opponents they met most (#783) at
/api/v1/me/insights/opponents, their upsets, best wins, and results by
rating gap (#731) at /api/v1/me/insights/highlights, their matches by
the other team's rating at the time (#786) at /api/v1/me/insights/match-map,
and where they stand in their age group and division (#738) at
/api/v1/me/insights/group-standing.
How the engine's predictions turned out, in the published evaluation and in
OPEN's own matches (`apps.insights.api.router`, #724, #735), the same for
everyone signed in, is at /api/v1/insights/predictions, and the weekly and
monthly community charts (#722, #723, #733) are at /api/v1/insights/community.

An app may add a second router when some of its operations belong under a
different prefix. `apps.matches.api.me_router` does this: it holds the
signed-in player's own match lists and is mounted at `me/`.
`apps.players.api.me_router`, the Account's own Player, and
`apps.players.club_api.me_router`, the player's own Clubs, are mounted at
`me/` too: ninja accepts several routers under one prefix. `players/` is
shared the same way, by the players router and the ratings router
(`apps.ratings.api.router`), and `organizer/` by the events router,
`apps.matches.api.organizer_router`, `apps.clubs.api.organizer_router`,
`apps.platform_links.api.organizer_router`, and
`apps.partners.organizer_api.organizer_router`.

Every operation needs an explicit `operation_id`: it names the method in the
generated client, so it must not change when a view is renamed. Building the
OpenAPI document raises `ImproperlyConfigured` for an operation in the
document that has none. An operation left out of the document
(`include_in_schema=False`) is not checked there; the test that walks every
operation of `api` covers it.

Errors raised while an operation runs (input that fails validation, a body
that does not parse, `Http404`, any `HttpError`, a failed `auth` check,
which returns 401, a `DuplicateMatchError`, which returns 409, a
`MatchValidationError`, which returns 422, a `MatchPermissionDenied` or
`MatchActionDenied`, which return 403, a `config.auth.MFARequired`, which
returns 403 `mfa_required` (ADR 0043), a `config.auth.AgreementsRequired`,
which returns 403 `agreements_required` (ADR 0082), and a
`MatchStateError`, which
returns 409 `conflict`) come back as `ErrorResponse` (see `config/api_errors.py`).
Every 409 carries a stable code from `config.conflicts.ConflictCode`
(ADR 0102): an operation that declares a 409 names its codes with
`openapi_extra=conflict_responses(...)`, and building the document
raises `ImproperlyConfigured` for a 409 without known codes, codes
without a 409, or a 409 with another schema. The document adds each
code's description to the 409's. Every operation that
takes input documents a 422 response with that schema, and may not declare
a different 422 schema. Every operation with `auth` (such as
`config.auth.account_auth`) documents a 401 and a 403 response with it.
The 403 names `agreements_required` only on the operations that hold an
Account for new agreement versions, read from their auth (not those with
`config.auth.account_auth_unheld`).
A partner operation (`apps.partners.auth.PartnerAuth`, ADR 0067) lists
its scopes in its security requirement, documents the `WWW-Authenticate`
header on its 401 and 403, and describes the 403 `insufficient_scope`
instead of `mfa_required` unless the operation also takes an Account.

Some component schemas are published by name (`PUBLISHED_SCHEMAS`): the
open submission format (#80, `apps.matches.submission_format`,
`docs/partners/match-payload.md`). They are added after ninja builds the
document, with the same clash rule as `ErrorResponse`: a component of the
same name must be identical. The partner match operations (#32, #72)
take or return each of them, so ninja generates the same definition and
the rule accepts it; the list keeps them in the document whatever an
operation's schema names.

Throttles (ADR 0030): a router whose operations need sign-in passes
`throttle=config.throttling.account_throttle` next to its `auth`, so they
share one per-Account budget. An operation's own `throttle=` replaces its
router's: a read that an AI assistant may make has one
`AppOrAssistantThrottle` (`apps.partners.throttles`), which counts the app's
session in that same budget, or search's in its own `SearchThrottle`, and an
assistant apart from both (#946). Reporting an Organizer or a Club keeps only
its `OrganizerReportThrottle` or `ClubReportThrottle`, the picture uploads and
reports keep only theirs, and a Club's member list, its ranking, and its
matches keep only the one `ClubMembersThrottle` they share. A public
operation (`auth=None`, such as the rating status) has only a
`config.throttling.ClientIPThrottle`. A partner operation
(`PartnerAuth`) passes `throttle=config.throttling.partner_throttle`, one
budget per Partner Application, never `account_throttle`, which would key
on the token (#119). The health
checks are never throttled. Every operation with a throttle documents a
429 response with `ErrorResponse` and a `Retry-After` header, and may not
declare a different 429 schema. It documents a 503 the same way, code
`unavailable`, for a throttle that cannot count because the cache does not
answer (`config/unavailable.py`, #933). It may declare a 503 of its own only
with `ErrorResponse`. A test walks every operation to pin this.
Two kinds of error never reach these handlers: a known path called with the
wrong method gets ninja's plain-text 405, and a path under /api/v1/ that
matches no operation gets Django's own 404 page.
"""

import tomllib
from collections.abc import Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.urls import URLPattern, URLResolver, path
from ninja import NinjaAPI, Schema
from ninja.errors import ValidationError, ValidationErrorContext
from ninja.openapi.schema import BODY_CONTENT_TYPES, OpenAPISchema
from ninja.schema import NinjaGenerateJsonSchema

from apps.accounts.api import router as accounts_router
from apps.clubs.api import organizer_router as clubs_organizer_router
from apps.clubs.api import router as organizers_router
from apps.clubs.club_api import club_router
from apps.embed.api import router as rating_cards_router
from apps.events.api import router as events_router
from apps.events.club_api import club_events_router
from apps.exports.api import me_router as exports_me_router
from apps.insights.api import me_router as insights_me_router
from apps.insights.api import router as insights_router
from apps.matches.api import me_router
from apps.matches.api import organizer_router as matches_organizer_router
from apps.matches.api import partner_router as matches_partner_router
from apps.matches.api import router as matches_router
from apps.matches.club_api import club_router as matches_club_router
from apps.matches.submission_format import (
    MatchSubmissionIn,
    SubmissionFailureOut,
    SubmittedMatchOut,
)
from apps.network.api import router as network_router
from apps.notifications.api import me_router as notifications_me_router
from apps.notifications.api import push_router
from apps.partners.api import me_router as partners_me_router
from apps.partners.api import partner_router as partners_partner_router
from apps.partners.assistant_auth import check_assistant_operations
from apps.partners.auth import PartnerAuth
from apps.partners.club_api import club_router as partners_club_router
from apps.partners.linked_apps_api import (
    linked_apps_router as partners_linked_apps_router,
)
from apps.partners.linking_api import link_router as partners_link_router
from apps.partners.organizer_api import organizer_router as partners_organizer_router
from apps.platform_links.api import organizer_router as platform_links_router
from apps.platform_links.player_api import linked_player_router
from apps.players.api import me_router as players_me_router
from apps.players.api import router as players_router
from apps.players.club_api import club_router as players_club_router
from apps.players.club_api import me_router as players_me_clubs_router
from apps.ratings.api import me_router as ratings_me_router
from apps.ratings.api import partner_router as ratings_partner_router
from apps.ratings.api import rankings_router
from apps.ratings.api import router as ratings_router
from apps.ratings.api import status_router as ratings_status_router
from apps.ratings.club_api import club_router as ratings_club_router
from apps.webhooks.api import partner_router as webhooks_partner_router
from config.api_docs import (
    API_CONTACT,
    API_DESCRIPTION,
    API_LICENSE,
    API_TAGS,
    OpenSwagger,
    api_servers,
    bind_openapi_json,
)
from config.api_errors import (
    THROTTLED_STATUS,
    UNAUTHORIZED_STATUS,
    VALIDATION_ERROR_STATUS,
    ErrorResponse,
    install_error_handlers,
)
from config.auth import MFA_REQUIRED_STATUS, SessionAuth, SessionTokenAuth
from config.conflicts import (
    CONFLICT_STATUS,
    ERROR_CODES_KEY,
    ConflictCode,
    conflict_description,
)
from config.health import router as health_router
from config.status import status_router as service_status_router
from config.unavailable import UNAVAILABLE_STATUS

_SCHEMA_REF = "#/components/schemas/{model}"

# Component schemas the document always shows: the open submission format
# (#80). The partner endpoints #32 and #72 use each of them too.
PUBLISHED_SCHEMAS: tuple[type[Schema], ...] = (
    MatchSubmissionIn,
    SubmittedMatchOut,
    SubmissionFailureOut,
)

if TYPE_CHECKING:
    from ninja.operation import Operation


class OpenNinjaAPI(NinjaAPI):
    """NinjaAPI with OPEN's error schema and required operation ids."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        install_error_handlers(self)

    def validation_error_from_error_contexts(
        self, error_contexts: list[ValidationErrorContext[Any]]
    ) -> ValidationError:
        errors: list[dict[str, Any]] = []
        for context in error_contexts:
            single_attr = getattr(context.model, "__read_from_single_attr__", None)
            for error in super().validation_error_from_error_contexts([context]).errors:
                errors.append(_wire_location(error, single_attr))
        return ValidationError(errors)

    def get_openapi_schema(
        self,
        *,
        path_prefix: str | None = None,
        path_params: dict[str, Any] | None = None,
    ) -> OpenAPISchema:
        schema = super().get_openapi_schema(
            path_prefix=path_prefix, path_params=path_params
        )
        _document_errors(
            schema,
            _throttled_operation_ids(self),
            _bearer_scopes(self),
            _held_operation_ids(self),
        )
        _document_parameter_descriptions(schema, _enum_parameter_descriptions(self))
        _add_component_schemas(
            schema, PUBLISHED_SCHEMAS, "a schema published ahead of its operation"
        )
        # Copied examples and generated clients call this origin (#578).
        schema["servers"] = api_servers(settings.BACKEND_URL)
        return schema

    def _get_urls(self) -> list[URLResolver | URLPattern]:
        # ninja's document view rebuilds the document on every request and
        # sends it uncached. OPEN's (config.api_docs.openapi_json) builds it
        # once per process and serves it with an ETag (#578). ninja 1.8's
        # private hook; config/tests/test_api_document_cache.py pins it.
        urls = super()._get_urls()
        for index, pattern in enumerate(urls):
            if isinstance(pattern, URLPattern) and pattern.name == "openapi-json":
                assert self.openapi_url  # noqa: S101 - for mypy: the route exists only when it is set
                view = bind_openapi_json(self)
                if self.docs_decorator:
                    # As ninja's get_openapi_urls does.
                    view = self.docs_decorator(view)
                urls[index] = path(
                    self.openapi_url.lstrip("/"), view, name="openapi-json"
                )
        return urls

    def get_openapi_operation_id(self, operation: "Operation") -> str:
        # ninja calls this while building the document, only for an operation
        # in it (include_in_schema=True) declared without an operation_id. Its
        # default invents one from the function name, which would change the
        # generated client whenever a view is renamed.
        view = operation.view_func
        raise ImproperlyConfigured(
            f"API operation {view.__module__}.{view.__qualname__} has no "
            "operation_id. Pass operation_id=... to its route decorator."
        )


def _wire_location(error: dict[str, Any], single_attr: str | None) -> dict[str, Any]:
    """Make a body error's location name the key the client sent.

    When an operation has one body parameter, ninja reads the whole body into
    it and puts the parameter's Python name second in the location
    (`["body", "payload", "items", 0]`). The client never sent that name, so
    it is dropped (`["body", "items", 0]`). With several body parameters the
    second item is a key in the body and stays.
    """
    loc = tuple(error.get("loc", ()))
    if single_attr and len(loc) > 1 and loc[0] == "body" and loc[1] == single_attr:
        return {**error, "loc": (loc[0], *loc[2:])}
    return error


# One security requirement's scopes per alternative of a ``PartnerAuth``.
BearerAlternatives = list[list[str]]


def _bearer_scopes(target: NinjaAPI) -> dict[str, list[BearerAlternatives | None]]:
    """For each operation with a ``PartnerAuth`` (or a subclass), by
    operation id: one entry per security requirement ninja writes for it,
    in order, holding a ``PartnerAuth``'s alternatives (each a list of
    scopes; one alternative unless it takes ``any_of``, #231) or None for
    another method."""
    result: dict[str, list[BearerAlternatives | None]] = {}
    for bound_router in target._get_bound_routers():
        for path_view in bound_router.path_operations.values():
            for operation in path_view.operations:
                # ninja writes one requirement per auth with a security schema.
                entries: list[BearerAlternatives | None] = [
                    [
                        [str(scope) for scope in alternative]
                        for alternative in auth.alternatives
                    ]
                    if isinstance(auth, PartnerAuth)
                    else None
                    for auth in operation.auth_callbacks
                    if hasattr(auth, "openapi_security_schema")
                ]
                if any(entry is not None for entry in entries):
                    result[str(operation.operation_id)] = entries
    return result


def _held_operation_ids(target: NinjaAPI) -> set[str]:
    """The operation ids of every operation whose Account auth holds an
    Account for new agreement versions (``config.auth.account_auth``, not
    ``account_auth_unheld``, ADR 0082): it takes an Account, and every
    Account auth it takes holds. One that skips the hold in any of them
    is not documented as held."""
    held: set[str] = set()
    for bound_router in target._get_bound_routers():
        for path_view in bound_router.path_operations.values():
            for operation in path_view.operations:
                accounts = [
                    auth
                    for auth in operation.auth_callbacks
                    if isinstance(auth, SessionTokenAuth | SessionAuth)
                ]
                if accounts and all(auth.hold_for_agreements for auth in accounts):
                    held.add(str(operation.operation_id))
    return held


def _throttled_operation_ids(target: NinjaAPI) -> set[str]:
    """The operation ids of every operation that has a throttle."""
    return {
        str(operation.operation_id)
        for bound_router in target._get_bound_routers()
        for path_view in bound_router.path_operations.values()
        for operation in path_view.operations
        if operation.throttle_objects
    }


def _enum_descriptions(
    properties: Mapping[str, dict[str, Any]], definitions: Mapping[str, dict[str, Any]]
) -> Iterator[tuple[str, str]]:
    """The name and own description of each field that refers to an enum,
    with those of the nested schemas, which ninja flattens."""
    for name, details in properties.items():
        if "$ref" not in details:
            continue
        definition = definitions[details["$ref"].rsplit("/", 1)[-1]]
        if "properties" in definition:
            yield from _enum_descriptions(definition["properties"], definitions)
        elif "description" in details:
            yield name, details["description"]


def _enum_parameter_descriptions(
    target: NinjaAPI,
) -> dict[tuple[str, str, str], str]:
    """The own description of every enum parameter that has one, by operation
    id, place (such as `query`), and name.

    Pydantic writes such a field as a `$ref` with the description beside it.
    ninja's `flatten_properties` replaces both with the enum's definition,
    so the document would show the enum's docstring (#730).
    """
    result: dict[tuple[str, str, str], str] = {}
    for bound_router in target._get_bound_routers():
        for path_view in bound_router.path_operations.values():
            for operation in path_view.operations:
                for model in operation.models:
                    source = model.__ninja_param_source__
                    if source in BODY_CONTENT_TYPES:
                        continue
                    found = model.model_json_schema(
                        schema_generator=NinjaGenerateJsonSchema
                    )
                    for name, description in _enum_descriptions(
                        found["properties"], found.get("$defs", {})
                    ):
                        key = (str(operation.operation_id), source, name)
                        result[key] = description
    return result


def _document_parameter_descriptions(
    schema: OpenAPISchema, descriptions: Mapping[tuple[str, str, str], str]
) -> None:
    """Give each parameter in ``descriptions`` its own field's text."""
    for path_item in schema.get("paths", {}).values():
        for operation in path_item.values():
            for parameter in operation.get("parameters", []):
                key = (operation["operationId"], parameter["in"], parameter["name"])
                if key in descriptions:
                    description = descriptions[key]
                    parameter["description"] = description
                    # A copy: the enum's component is the same object.
                    parameter["schema"] = {
                        **parameter["schema"],
                        "description": description,
                    }


def _document_throttled(
    operation: dict[str, Any], error_ref: dict[str, str], response: dict[str, Any]
) -> None:
    """Document the 429 a throttled operation returns, with `Retry-After`.

    An operation may declare its own 429 only with `ErrorResponse`, the
    schema a throttle's refusal always returns.
    """
    responses = operation.setdefault("responses", {})
    # ninja keys responses by int status; JSON rendering makes them strings.
    declared = [code for code in responses if str(code) == str(THROTTLED_STATUS)]
    for code in declared:
        content = responses[code].get("content", {}).get("application/json", {})
        if content.get("schema") != error_ref:
            raise ImproperlyConfigured(
                f"API operation {operation.get('operationId')} declares its own "
                f"{THROTTLED_STATUS} response, but a throttle always returns "
                f"{ErrorResponse.__name__}. Remove it or declare "
                f"{ErrorResponse.__name__}."
            )
        responses[code] = response
    if not declared:
        responses[THROTTLED_STATUS] = response


_UNAVAILABLE_DESCRIPTION = (
    "Code `unavailable`: OPEN cannot answer right now. Retry after the seconds "
    "in Retry-After."
)

# Follows an operation's own description of its 503.
_OWN_UNAVAILABLE_DESCRIPTION = (
    "Code `error`: the case that the operation's description names, with no "
    "Retry-After."
)


def _document_unavailable(
    operation: dict[str, Any], error_ref: dict[str, str], response: dict[str, Any]
) -> None:
    """Document the 503 a throttled operation returns when the cache does
    not answer (#933), with `Retry-After`.

    An operation may declare its own 503 only with `ErrorResponse`. It
    keeps its description, with this case added.
    """
    responses = operation.setdefault("responses", {})
    # ninja keys responses by int status; JSON rendering makes them strings.
    declared = [code for code in responses if str(code) == str(UNAVAILABLE_STATUS)]
    for code in declared:
        content = responses[code].get("content", {}).get("application/json", {})
        if content.get("schema") != error_ref:
            raise ImproperlyConfigured(
                f"API operation {operation.get('operationId')} declares its own "
                f"{UNAVAILABLE_STATUS} response, but a throttled operation's "
                f"{UNAVAILABLE_STATUS} always returns {ErrorResponse.__name__}. "
                f"Declare {ErrorResponse.__name__}."
            )
        own = responses[code].get("description", "").rstrip()
        if own and not own.endswith("."):
            own = f"{own}."
        responses[code] = {
            **responses[code],
            "description": (
                f"{own} {_OWN_UNAVAILABLE_DESCRIPTION} {_UNAVAILABLE_DESCRIPTION}"
            ).strip(),
            "headers": {**responses[code].get("headers", {}), **response["headers"]},
        }
    if not declared:
        responses[UNAVAILABLE_STATUS] = response


_MFA_REQUIRED_DESCRIPTION = (
    "Code `mfa_required`: an Account that must have two-factor "
    "authentication (staff, superusers, moderators, and owners of a "
    "production application) and has none, or an Account with it whose "
    "session did not pass it, such as a password-only session. It can "
    "still use allauth's endpoints to set it up or sign in with it. "
    "Code `reauthentication_required`: the operation needs a recent "
    "reauthentication, or for an admin change to an Organizer or Club and "
    "a results upload or its preview a recent two-factor step (any "
    "sign-in step for an Account without two-factor authentication); confirm through allauth's "
    "`auth/2fa/reauthenticate`, `auth/webauthn/reauthenticate`, or "
    "`auth/reauthenticate`, then retry. Only operations whose description "
    "says so return it."
)


_AGREEMENTS_REQUIRED_DESCRIPTION = (
    "Code `agreements_required`: the Account has not accepted the current "
    "version of the Terms of Service or the Privacy Policy. Read "
    "`get_agreements`, show the pending ones, accept them with "
    "`accept_agreements`, then retry."
)


_INSUFFICIENT_SCOPE_DESCRIPTION = (
    "Code `insufficient_scope`: the access token is valid but does not hold "
    "every scope the operation lists. `WWW-Authenticate` names them."
)

_BEARER_CHALLENGE_HEADER = {
    "WWW-Authenticate": {
        "description": (
            "The Bearer challenge (RFC 6750), on a refusal of the access "
            'token: `error="invalid_token"` for a token that is unknown, '
            "expired, revoked, or not usable, none for a request without "
            'one, and `error="insufficient_scope"` with `scope` on a 403.'
        ),
        "schema": {"type": "string"},
    }
}


def _document_mfa_required(
    operation: dict[str, Any],
    error_ref: dict[str, str],
    description: str = _MFA_REQUIRED_DESCRIPTION,
) -> None:
    """Document the 403 `mfa_required` and `reauthentication_required` on a
    signed-in operation (ADR 0043, #232), or the given ``description`` of
    its 403 (a partner operation's `insufficient_scope`, ADR 0067)."""
    responses = operation.setdefault("responses", {})
    # ninja keys responses by int status; JSON rendering makes them strings.
    declared = [code for code in responses if str(code) == str(MFA_REQUIRED_STATUS)]
    for code in declared:
        content = responses[code].get("content", {}).get("application/json", {})
        if content.get("schema") != error_ref:
            raise ImproperlyConfigured(
                f"API operation {operation.get('operationId')} declares its own "
                f"{MFA_REQUIRED_STATUS} response, but a signed-in operation's "
                f"403 always returns {ErrorResponse.__name__}. Declare "
                f"{ErrorResponse.__name__}."
            )
        own = responses[code].get("description", "").rstrip()
        if own and not own.endswith("."):
            own = f"{own}."
        responses[code] = {
            **responses[code],
            "description": f"{own} {description}".strip(),
        }
    if not declared:
        responses[MFA_REQUIRED_STATUS] = {
            "description": description,
            "content": {"application/json": {"schema": error_ref}},
        }


def _document_security(
    operation: dict[str, Any],
    error_ref: dict[str, str],
    unauthorized: dict[str, Any],
    bearer: Sequence[BearerAlternatives | None],
    held: bool,
) -> None:
    """Document the 401 and 403 of an operation that takes auth.

    ``held`` adds the 403 `agreements_required` (ADR 0082) for an
    operation whose Account auth holds for new agreement versions.
    ``bearer`` is the operation's ``_bearer_scopes`` entry (empty for an
    operation without ``PartnerAuth``): each ``PartnerAuth``'s scopes fill
    its security requirement, whose scopes ninja leaves empty, one
    requirement per alternative (``any_of``, #231), and the 401 and 403
    also document the challenge header.
    """
    security = operation["security"]
    entries = bearer or [None] * len(security)
    if len(entries) != len(security):
        raise ImproperlyConfigured(
            f"API operation {operation.get('operationId')} with PartnerAuth "
            "sets its own security in openapi_extra. Remove it: the document "
            "lists each PartnerAuth's scopes itself."
        )
    partner = []
    requirements: list[dict[str, list[str]]] = []
    for requirement, alternatives in zip(security, entries, strict=True):
        if alternatives is None:
            requirements.append(requirement)
            continue
        (name,) = requirement
        for scopes in alternatives:
            partner_requirement = {name: list(scopes)}
            requirements.append(partner_requirement)
            partner.append(partner_requirement)
    security[:] = requirements
    responses = operation.setdefault("responses", {})
    account_descriptions = [_MFA_REQUIRED_DESCRIPTION]
    if held:
        account_descriptions.append(_AGREEMENTS_REQUIRED_DESCRIPTION)
    if not partner:
        responses[UNAUTHORIZED_STATUS] = unauthorized
        _document_mfa_required(operation, error_ref, " ".join(account_descriptions))
        return
    responses[UNAUTHORIZED_STATUS] = {
        **unauthorized,
        "headers": _BEARER_CHALLENGE_HEADER,
    }
    descriptions = [_INSUFFICIENT_SCOPE_DESCRIPTION]
    if len(partner) < len(security):
        descriptions[:0] = account_descriptions
    _document_mfa_required(operation, error_ref, " ".join(descriptions))
    # ninja keys responses by int status; JSON rendering makes them strings.
    for code, forbidden in responses.items():
        if str(code) == str(MFA_REQUIRED_STATUS):
            forbidden["headers"] = {
                **forbidden.get("headers", {}),
                **_BEARER_CHALLENGE_HEADER,
            }


def _document_conflicts(operation: dict[str, Any], error_ref: dict[str, str]) -> None:
    """Check and describe an operation's 409 codes (#470, ADR 0102).

    A 409 must declare ``ErrorResponse`` and name its codes, each a
    ``ConflictCode``, as ``x-error-codes`` (``conflict_responses`` in the
    operation's ``openapi_extra``); no other response may name codes, and
    codes need a declared 409. Each code's description follows the 409's
    own description.
    """
    operation_id = operation.get("operationId")
    known = {code.value for code in ConflictCode}
    # ninja keys responses by int status; JSON rendering makes them strings.
    for status, response in operation.get("responses", {}).items():
        codes = response.get(ERROR_CODES_KEY)
        if str(status) != str(CONFLICT_STATUS):
            if codes is not None:
                raise ImproperlyConfigured(
                    f"API operation {operation_id} names {ERROR_CODES_KEY} on "
                    f"its {status} response. Only a {CONFLICT_STATUS} carries "
                    "them."
                )
            continue
        # Only the merged codes, and nothing ninja wrote: no 409 declared.
        if set(response) <= {ERROR_CODES_KEY}:
            raise ImproperlyConfigured(
                f"API operation {operation_id} names {ERROR_CODES_KEY} but "
                f"declares no {CONFLICT_STATUS} response. Declare "
                f"{CONFLICT_STATUS}: {ErrorResponse.__name__}, or remove them."
            )
        # A declared 409 with no schema (409: None) has no content.
        content = response.get("content", {}).get("application/json", {})
        if content.get("schema") != error_ref:
            raise ImproperlyConfigured(
                f"API operation {operation_id} declares its own "
                f"{CONFLICT_STATUS} response, but every {CONFLICT_STATUS} "
                f"returns {ErrorResponse.__name__}. Declare "
                f"{ErrorResponse.__name__}."
            )
        if not isinstance(codes, list) or not codes:
            raise ImproperlyConfigured(
                f"API operation {operation_id} declares a {CONFLICT_STATUS} "
                "with no codes. Pass openapi_extra=conflict_responses(...) "
                "with its ConflictCode values."
            )
        unknown = [code for code in codes if code not in known]
        if unknown:
            raise ImproperlyConfigured(
                f"API operation {operation_id} names {CONFLICT_STATUS} codes "
                "that are not ConflictCode values. Add them to "
                "config.conflicts first."
            )
        own = response.get("description", "").rstrip()
        if own and not own.endswith("."):
            own = f"{own}."
        response["description"] = f"{own} {conflict_description(codes)}".strip()


def _add_component_schemas(
    schema: OpenAPISchema, models: Sequence[type[Schema]], what: str
) -> None:
    """Add each of ``models`` and the schemas it refers to as components.

    A component of the same name that ninja already generated must be
    identical, or building the document raises ``ImproperlyConfigured``:
    two different schemas would share one name.
    """
    schemas = schema.setdefault("components", {}).setdefault("schemas", {})
    for model in models:
        model_schema = model.model_json_schema(
            ref_template=_SCHEMA_REF, schema_generator=NinjaGenerateJsonSchema
        )
        definitions = {**model_schema.pop("$defs", {}), model.__name__: model_schema}
        for name, definition in definitions.items():
            if name in schemas and schemas[name] != definition:
                raise ImproperlyConfigured(
                    f"An API schema named {name} clashes with {what} of the "
                    "same name. Rename the API schema."
                )
            schemas[name] = definition


def _document_errors(
    schema: OpenAPISchema,
    throttled: set[str],
    bearer: Mapping[str, Sequence[BearerAlternatives | None]],
    held: set[str],
) -> None:
    """Add `ErrorResponse`, a 422 response to every operation with input, a
    401 and a 403 response to every operation that takes auth, and a 429
    and a 503 response to every operation in `throttled` (the 503 is for a
    throttle that cannot count, #933).

    The 403 is `mfa_required` (ADR 0043), or `reauthentication_required`
    on the operations that need a recent reauthentication or step-up
    (#116, #232); the one description names both codes. An operation that
    declares its own 403 keeps its description, with these cases added,
    and must declare `ErrorResponse`, the schema every 403 returns. The
    operations in ``held`` also name `agreements_required` (ADR 0082).
    ``bearer`` maps an operation id to the scopes of each ``PartnerAuth``
    it takes (``_document_security``). Every 409 must name its
    ``ConflictCode`` values (``_document_conflicts``, ADR 0102)."""
    _add_component_schemas(schema, (ErrorResponse,), "the shared error schema")

    error_ref = {"$ref": _SCHEMA_REF.format(model=ErrorResponse.__name__)}
    response = {
        "description": "The request is not valid.",
        "content": {"application/json": {"schema": error_ref}},
    }
    unauthorized = {
        "description": "The request is not authenticated.",
        "content": {"application/json": {"schema": error_ref}},
    }
    too_many = {
        "description": "Too many requests. Retry after the seconds in Retry-After.",
        "headers": {
            "Retry-After": {
                "description": (
                    "Seconds until the request can be allowed again: when the "
                    "refusing limit resets, or when a later limit that is "
                    "already used up resets."
                ),
                "schema": {"type": "integer", "minimum": 1},
            }
        },
        "content": {"application/json": {"schema": error_ref}},
    }
    unavailable = {
        "description": _UNAVAILABLE_DESCRIPTION,
        "headers": {
            "Retry-After": {
                "description": "Seconds to wait before sending the request again.",
                "schema": {"type": "integer", "minimum": 1},
            }
        },
        "content": {"application/json": {"schema": error_ref}},
    }
    for path_item in schema.get("paths", {}).values():
        for operation in path_item.values():
            _document_conflicts(operation, error_ref)
            if operation.get("operationId") in throttled:
                _document_throttled(operation, error_ref, too_many)
                _document_unavailable(operation, error_ref, unavailable)
            if operation.get("security"):
                _document_security(
                    operation,
                    error_ref,
                    unauthorized,
                    bearer.get(operation.get("operationId", ""), []),
                    operation.get("operationId") in held,
                )
            has_input = bool(operation.get("parameters")) or "requestBody" in operation
            if not has_input:
                continue
            responses = operation.setdefault("responses", {})
            # ninja keys responses by int status; JSON rendering makes them strings.
            declared = [
                body
                for code, body in responses.items()
                if str(code) == str(VALIDATION_ERROR_STATUS)
            ]
            if not declared:
                responses[VALIDATION_ERROR_STATUS] = response
                continue
            content = declared[0].get("content", {}).get("application/json", {})
            if content.get("schema") != error_ref:
                raise ImproperlyConfigured(
                    f"API operation {operation.get('operationId')} declares its own "
                    f"{VALIDATION_ERROR_STATUS} response, but input validation "
                    f"always returns {ErrorResponse.__name__}. Remove it or "
                    f"declare {ErrorResponse.__name__}."
                )


# The release version, the tag without its "v" (#914). It is written once, in
# pyproject.toml, and raised only for a release (docs/deployment.md, "Releases and
# deploys"). The project is never installed as a package, so there is no
# package metadata to read. A missing version stops the app from starting.
RELEASE_VERSION: str = tomllib.loads(
    (settings.BASE_DIR / "pyproject.toml").read_text(encoding="utf-8")
)["project"]["version"]

api = OpenNinjaAPI(
    title="OPEN API",
    version=RELEASE_VERSION,
    description=API_DESCRIPTION,
    openapi_extra={
        "info": {"contact": API_CONTACT, "license": API_LICENSE},
        "tags": API_TAGS,
    },
    urls_namespace="api-v1",
    docs=OpenSwagger(),
    docs_url="/docs",
    openapi_url="/openapi.json",
)

api.add_router("health/", health_router)
api.add_router("status/", ratings_status_router)
api.add_router("status/", service_status_router)
api.add_router("status/", network_router)
api.add_router("accounts/", accounts_router)
api.add_router("matches/", matches_router)
api.add_router("players/", players_router)
api.add_router("players/", ratings_router)
api.add_router("me/", me_router)
api.add_router("me/", players_me_router)
api.add_router("me/", players_me_clubs_router)
api.add_router("me/", exports_me_router)
api.add_router("me/", notifications_me_router)
api.add_router("me/", partners_me_router)
api.add_router("me/", partners_link_router)
api.add_router("me/", partners_linked_apps_router)
api.add_router("me/", ratings_me_router)
api.add_router("me/", insights_me_router)
api.add_router("insights/", insights_router)
api.add_router("push/", push_router)
api.add_router("organizer/", events_router)
api.add_router("organizer/", matches_organizer_router)
api.add_router("organizer/", clubs_organizer_router)
api.add_router("organizer/", platform_links_router)
api.add_router("organizer/", partners_organizer_router)
api.add_router("organizers/", organizers_router)
api.add_router("partner/", matches_partner_router)
api.add_router("partner/", ratings_partner_router)
api.add_router("partner/", partners_partner_router)
api.add_router("partner/", webhooks_partner_router)
# No trailing slash: the create is POST /api/v1/clubs, and a "clubs/"
# prefix would make it /api/v1/clubs/ (the bare path then redirects).
api.add_router("clubs", club_router)
api.add_router("clubs", partners_club_router)
api.add_router("clubs", club_events_router)
api.add_router("clubs", players_club_router)
api.add_router("clubs", ratings_club_router)
api.add_router("clubs", matches_club_router)
# No trailing slash either: the ranking is GET /api/v1/rankings.
api.add_router("rankings", rankings_router)
api.add_router("rating-cards", rating_cards_router)
# No trailing slash: the linked player is GET /api/v1/me (#75), their age
# and gender division GET /api/v1/me/eligibility (#563), and the platform's
# link PUT /api/v1/me/platform-link.
api.add_router("me", linked_player_router)

# The reads that an AI assistant may make are a fixed list (#946, ADR 0192).
# Raises when the operations differ from it: `manage.py check` fails, and a
# server answers every request with a 500 and never becomes ready.
check_assistant_operations(api)
