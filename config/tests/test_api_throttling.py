"""Throttles on the real OPEN API (issue #34, ADR 0030).

Every operation that needs sign-in shares one per-Account throttle,
except player search, which keeps only its own ``SearchThrottle`` (ADR
0018), and reporting an Organizer, which keeps only its own
``OrganizerReportThrottle`` (#271), and requesting a data export, which
keeps only its own ``DataExportThrottle`` (#39), and inviting an
Organizer member, which keeps only its own ``OrganizerInviteThrottle``
(#229), and inviting a Club admin, which keeps only its own
``ClubInviteThrottle`` (#230), and reporting a Club, which keeps only its
own ``ClubReportThrottle`` (#888), and uploading and reporting a Club's
picture, which keep only ``ClubPictureThrottle`` and
``ClubPictureReportThrottle`` (#885), and a Club's member list, its
ranking, and its matches, which share one ``ClubMembersThrottle`` (#884,
#886, #887). Every partner operation (one with a
``PartnerAuth``) has only the per-application ``partner_throttle``
(#119). The public operations (the rating status,
#140) need no sign-in and have only a client IP throttle. An operation that
takes an AI assistant's API token too (#946) has one throttle that counts the
app's session in that same Account throttle, or in search's own. The health
checks are never throttled.
A refused request gets a 429 ``ErrorResponse`` with code ``throttled``
and a ``Retry-After`` header, and the OpenAPI document says so on every
throttled operation.
Made-up data only.
"""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest
from django.test import Client, override_settings
from ninja import Schema
from ninja.operation import Operation
from openapi_spec_validator import validate

from apps.accounts.tests.agreements import UNHELD_OPERATIONS
from apps.accounts.tests.factories import UserFactory
from apps.clubs.api import OrganizerInviteThrottle, OrganizerReportThrottle
from apps.clubs.club_api import (
    ClubInviteThrottle,
    ClubPictureReportThrottle,
    ClubPictureThrottle,
    ClubReportThrottle,
)
from apps.exports.api import DataExportThrottle
from apps.partners.assistant_auth import ASSISTANT_OPERATIONS, assistant_read_auth
from apps.partners.auth import PartnerAuth
from apps.partners.linked_apps_api import LinkedAppsThrottle
from apps.partners.linking_api import browser_auth
from apps.partners.scopes import Scope
from apps.partners.throttles import AppOrAssistantThrottle
from apps.players.api import SearchThrottle
from apps.players.club_api import ClubMembersThrottle
from apps.ratings.api import RankingThrottle, RatingSimulationThrottle
from config.api import OpenNinjaAPI, api
from config.api_errors import ErrorResponse
from config.auth import account_auth, account_auth_unheld
from config.throttling import (
    AccountThrottle,
    ClientIPThrottle,
    account_throttle,
    partner_throttle,
)

ME = "/api/v1/accounts/me"
AWAITING = "/api/v1/me/matches/awaiting-confirmation"
SEARCH = "/api/v1/players/search"
LIVE = "/api/v1/health/live"
ERROR_REF = "#/components/schemas/ErrorResponse"
HEALTH_OPERATIONS = {"health_live", "health_ready"}
# Operations anyone may call without sign-in, throttled per client IP.
PUBLIC_OPERATIONS = {
    "status_ratings",
    "status_email",
    "status_webhooks",
    "get_network_status",
    "list_listed_organizers",
}
# Signed-in operations with their own throttle instead of the Account one.
OWN_THROTTLE_OPERATIONS = {
    "search_players",
    "report_organizer",
    "report_club",
    "request_data_export",
    "list_linked_apps",
    "revoke_linked_app",
    "invite_organizer_member",
    "invite_club_admin",
    "list_rankings",
    "get_rating_simulation",
    "upload_my_player_picture",
    "report_player_picture",
    "upload_club_picture",
    "report_club_picture",
    "list_club_members",
    "list_club_rankings",
    "list_club_matches",
}
# Signed in by the browser session only (Log in with OPEN consent, #75):
# the app client's session token must not answer a link request.
BROWSER_ONLY_OPERATIONS = {
    "get_link_request",
    "approve_link_request",
    "deny_link_request",
}
THROTTLED = {"code": "throttled", "message": "Too many requests.", "errors": []}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _operations(target: OpenNinjaAPI) -> list[Operation]:
    """Every operation of every router mounted on the API."""
    return [
        operation
        for bound_router in target._get_bound_routers()
        for path_view in bound_router.path_operations.values()
        for operation in path_view.operations
    ]


def _by_id() -> dict[str, Operation]:
    return {str(operation.operation_id): operation for operation in _operations(api)}


def _is_partner(operation: Operation) -> bool:
    """Whether any of the operation's auth methods is a ``PartnerAuth``."""
    return any(isinstance(auth, PartnerAuth) for auth in operation.auth_callbacks)


def _signed_in() -> Client:
    client = Client()
    client.force_login(UserFactory.create())
    return client


# Which operations have which throttles


def test_operation_walk_covers_the_api() -> None:
    operations = _by_id()

    assert {"get_current_account", "search_players", "health_live"} <= set(operations)
    assert len(operations) == len(_operations(api))


def test_every_signed_in_operation_shares_the_account_throttle() -> None:
    for operation_id, operation in _by_id().items():
        if (
            operation_id
            in HEALTH_OPERATIONS | PUBLIC_OPERATIONS | OWN_THROTTLE_OPERATIONS
            or _is_partner(operation)
        ):
            continue
        expected: list[object]
        if operation_id in ASSISTANT_OPERATIONS:
            assert operation.auth_callbacks == assistant_read_auth, operation_id
            [throttle] = operation.throttle_objects
            assert isinstance(throttle, AppOrAssistantThrottle), operation_id
            assert throttle.app is account_throttle, operation_id
            continue
        if operation_id in BROWSER_ONLY_OPERATIONS:
            expected = list(browser_auth)
        elif operation_id in UNHELD_OPERATIONS:
            expected = list(account_auth_unheld)
        else:
            expected = list(account_auth)
        assert operation.auth_callbacks == expected, operation_id
        assert operation.throttle_objects == [account_throttle], operation_id
        assert operation.throttle_objects[0] is account_throttle, operation_id


def _partner_throttle_problems(target: OpenNinjaAPI) -> set[str]:
    """The partner operations of ``target`` without exactly the partner
    throttle.

    account_throttle would key on the token's pk (#119), so a partner
    operation, even one that also takes account_auth, has only the
    partner throttle, which passes Account requests to account_throttle.
    """
    return {
        str(operation.operation_id)
        for operation in _operations(target)
        if _is_partner(operation)
        and (
            len(operation.throttle_objects) != 1
            or operation.throttle_objects[0] is not partner_throttle
        )
    }


def test_every_partner_operation_has_only_the_partner_throttle() -> None:
    assert _partner_throttle_problems(api) == set()
    partner = {op_id for op_id, op in _by_id().items() if _is_partner(op)}
    assert not partner & OWN_THROTTLE_OPERATIONS


def test_the_partner_walk_finds_a_partner_operation_with_another_throttle() -> None:
    target = OpenNinjaAPI(urls_namespace=f"test-partner-walk-{uuid.uuid4().hex}")
    scope = [Scope.RATINGS_READ]
    target.get("/a", auth=PartnerAuth(scopes=scope), operation_id="no_throttle")(_ok)
    target.get(
        "/b",
        auth=PartnerAuth(scopes=scope),
        throttle=account_throttle,
        operation_id="account_throttle",
    )(_ok)
    target.get(
        "/c",
        auth=[*account_auth, PartnerAuth(scopes=scope)],
        throttle=[partner_throttle, account_throttle],
        operation_id="two_throttles",
    )(_ok)
    target.get(
        "/d",
        auth=[*account_auth, PartnerAuth(scopes=scope)],
        throttle=partner_throttle,
        operation_id="mixed_ok",
    )(_ok)
    target.get(
        "/e",
        auth=PartnerAuth(scopes=scope),
        throttle=partner_throttle,
        operation_id="partner_ok",
    )(_ok)

    assert _partner_throttle_problems(target) == {
        "no_throttle",
        "account_throttle",
        "two_throttles",
    }


def _ok(request: HttpRequest) -> dict[str, bool]:
    return {"ok": True}


def test_search_has_only_its_own_throttle() -> None:
    operation = _by_id()["search_players"]

    [throttle] = operation.throttle_objects
    assert isinstance(throttle, AppOrAssistantThrottle)
    assert isinstance(throttle.app, SearchThrottle)
    assert not isinstance(throttle.app, AccountThrottle)
    # An AI assistant's searches have counters of their own.
    [_, extra] = throttle.assistant
    assert isinstance(extra, SearchThrottle)
    assert extra is not throttle.app
    assert extra.scope != throttle.app.scope


def test_rankings_have_only_their_own_throttle() -> None:
    operation = _by_id()["list_rankings"]

    assert len(operation.throttle_objects) == 1
    assert isinstance(operation.throttle_objects[0], RankingThrottle)
    assert not isinstance(operation.throttle_objects[0], AccountThrottle)


def test_the_score_simulation_has_only_its_own_throttle() -> None:
    operation = _by_id()["get_rating_simulation"]

    assert operation.auth_callbacks == account_auth
    assert len(operation.throttle_objects) == 1
    assert isinstance(operation.throttle_objects[0], RatingSimulationThrottle)
    assert not isinstance(operation.throttle_objects[0], AccountThrottle)


def test_organizer_report_has_only_its_own_throttle() -> None:
    operation = _by_id()["report_organizer"]

    assert operation.auth_callbacks == account_auth
    assert len(operation.throttle_objects) == 1
    assert isinstance(operation.throttle_objects[0], OrganizerReportThrottle)
    assert not isinstance(operation.throttle_objects[0], AccountThrottle)


def test_club_report_has_only_its_own_throttle() -> None:
    operation = _by_id()["report_club"]

    assert operation.auth_callbacks == account_auth
    assert len(operation.throttle_objects) == 1
    assert isinstance(operation.throttle_objects[0], ClubReportThrottle)
    assert not isinstance(operation.throttle_objects[0], AccountThrottle)


@pytest.mark.parametrize(
    ("operation_id", "throttle"),
    [
        ("upload_club_picture", ClubPictureThrottle),
        ("report_club_picture", ClubPictureReportThrottle),
        ("list_club_members", ClubMembersThrottle),
        ("list_club_rankings", ClubMembersThrottle),
        ("list_club_matches", ClubMembersThrottle),
    ],
)
def test_a_club_operation_has_only_its_own_throttle(
    operation_id: str, throttle: type
) -> None:
    operation = _by_id()[operation_id]

    assert operation.auth_callbacks == account_auth
    [only] = operation.throttle_objects
    assert isinstance(only, throttle)


def test_a_clubs_members_ranking_and_matches_share_one_throttle() -> None:
    operations = _by_id()

    [members] = operations["list_club_members"].throttle_objects
    [ranking] = operations["list_club_rankings"].throttle_objects
    [matches] = operations["list_club_matches"].throttle_objects

    assert members is ranking
    assert members is matches


def test_organizer_invite_has_only_its_own_throttle() -> None:
    operation = _by_id()["invite_organizer_member"]

    assert operation.auth_callbacks == account_auth
    assert len(operation.throttle_objects) == 1
    assert isinstance(operation.throttle_objects[0], OrganizerInviteThrottle)
    assert not isinstance(operation.throttle_objects[0], AccountThrottle)


def test_club_invite_has_only_its_own_throttle() -> None:
    operation = _by_id()["invite_club_admin"]

    assert operation.auth_callbacks == account_auth
    assert len(operation.throttle_objects) == 1
    assert isinstance(operation.throttle_objects[0], ClubInviteThrottle)
    assert not isinstance(operation.throttle_objects[0], AccountThrottle)


def test_data_export_request_has_only_its_own_throttle() -> None:
    operation = _by_id()["request_data_export"]

    assert operation.auth_callbacks == account_auth_unheld
    assert len(operation.throttle_objects) == 1
    assert isinstance(operation.throttle_objects[0], DataExportThrottle)
    assert not isinstance(operation.throttle_objects[0], AccountThrottle)


@pytest.mark.parametrize(
    ("operation_id", "scope"),
    [
        ("list_linked_apps", "linked_apps"),
        ("revoke_linked_app", "linked_app_removal"),
    ],
)
def test_a_linked_app_operation_has_only_its_own_throttle(
    operation_id: str, scope: str
) -> None:
    operation = _by_id()[operation_id]

    assert operation.auth_callbacks == account_auth
    [throttle] = operation.throttle_objects
    assert isinstance(throttle, LinkedAppsThrottle)
    assert throttle.scope == scope


def test_operation_throttle_replaces_the_router_throttle() -> None:
    (players_router,) = [
        bound_router
        for bound_router in api._get_bound_routers()
        if "/search" in bound_router.path_operations
    ]

    assert players_router.throttle is account_throttle
    (search,) = players_router.path_operations["/search"].operations
    assert account_throttle not in search.throttle_objects


def test_health_checks_are_never_throttled() -> None:
    operations = _by_id()

    for operation_id in HEALTH_OPERATIONS:
        assert operations[operation_id].throttle_objects == [], operation_id


# Name kept from #34: it also expects the public operations.
def test_every_operation_without_sign_in_is_a_health_check() -> None:
    unauthenticated = {
        operation_id
        for operation_id, operation in _by_id().items()
        if not operation.auth_callbacks
    }

    assert unauthenticated == HEALTH_OPERATIONS | PUBLIC_OPERATIONS


def test_every_public_operation_has_only_a_client_ip_throttle() -> None:
    operations = _by_id()

    for operation_id in PUBLIC_OPERATIONS:
        operation = operations[operation_id]
        assert not operation.auth_callbacks, operation_id
        assert len(operation.throttle_objects) == 1, operation_id
        assert isinstance(operation.throttle_objects[0], ClientIPThrottle), operation_id


# Behavior through Django


@pytest.mark.django_db
@override_settings(API_ACCOUNT_THROTTLE_PER_MINUTE=2, API_ACCOUNT_THROTTLE_PER_DAY=100)
def test_past_the_limit_is_a_throttled_error_with_retry_after() -> None:
    client = _signed_in()
    assert [client.get(ME).status_code for _ in range(2)] == [200, 200]

    response = client.get(ME)

    assert response.status_code == 429
    assert response.json() == THROTTLED
    retry_after = response["Retry-After"]
    assert retry_after.isdigit()
    assert 1 <= int(retry_after) <= 60


@pytest.mark.django_db
@override_settings(API_ACCOUNT_THROTTLE_PER_MINUTE=1, API_ACCOUNT_THROTTLE_PER_DAY=1)
def test_day_refusal_retry_after_is_until_the_day_ends() -> None:
    client = _signed_in()
    assert client.get(ME).status_code == 200

    response = client.get(ME)

    assert response.status_code == 429
    assert 1 <= int(response["Retry-After"]) <= 86_400


@pytest.mark.django_db
@override_settings(API_ACCOUNT_THROTTLE_PER_MINUTE=2, API_ACCOUNT_THROTTLE_PER_DAY=100)
def test_operations_share_one_account_budget() -> None:
    client = _signed_in()
    assert client.get(ME).status_code == 200
    assert client.get(AWAITING).status_code == 200

    assert client.get(ME).status_code == 429
    assert client.get(AWAITING).status_code == 429


@pytest.mark.django_db
@override_settings(API_ACCOUNT_THROTTLE_PER_MINUTE=2, API_ACCOUNT_THROTTLE_PER_DAY=100)
def test_accounts_have_separate_budgets() -> None:
    first = _signed_in()
    for _ in range(2):
        first.get(ME)
    assert first.get(ME).status_code == 429

    assert _signed_in().get(ME).status_code == 200


@pytest.mark.django_db
@override_settings(API_ACCOUNT_THROTTLE_PER_MINUTE=2, API_ACCOUNT_THROTTLE_PER_DAY=100)
def test_search_does_not_use_the_account_budget() -> None:
    client = _signed_in()
    for _ in range(5):
        assert client.get(SEARCH, {"q": "sam"}).status_code == 200

    assert [client.get(ME).status_code for _ in range(3)] == [200, 200, 429]
    assert client.get(SEARCH, {"q": "sam"}).status_code == 200


@pytest.mark.django_db
@override_settings(API_ACCOUNT_THROTTLE_PER_MINUTE=1, API_ACCOUNT_THROTTLE_PER_DAY=1)
def test_unauthenticated_requests_are_not_counted() -> None:
    assert [Client().get(ME).status_code for _ in range(3)] == [401] * 3
    assert not cache._cache  # type: ignore[attr-defined]


@pytest.mark.django_db
@override_settings(API_ACCOUNT_THROTTLE_PER_MINUTE=1, API_ACCOUNT_THROTTLE_PER_DAY=1)
def test_health_is_never_throttled() -> None:
    for _ in range(20):
        assert Client().get(LIVE).status_code == 200
    client = _signed_in()
    for _ in range(5):
        assert client.get(LIVE).status_code == 200


@pytest.mark.django_db
def test_a_changed_rate_applies_on_the_next_request() -> None:
    client = _signed_in()
    with override_settings(API_ACCOUNT_THROTTLE_PER_MINUTE=1):
        assert client.get(ME).status_code == 200
        assert client.get(ME).status_code == 429

    with override_settings(API_ACCOUNT_THROTTLE_PER_MINUTE=3):
        assert client.get(ME).status_code == 200


# The OpenAPI document


def _document() -> dict[str, Any]:
    document: dict[str, Any] = api.get_openapi_schema(path_prefix="/api/v1/")
    return document


def _document_operations(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        operation["operationId"]: operation
        for path_item in document["paths"].values()
        for operation in path_item.values()
    }


def _response(operation: dict[str, Any], status: int) -> dict[str, Any] | None:
    for code, body in operation["responses"].items():
        if str(code) == str(status):
            found: dict[str, Any] = body
            return found
    return None


def test_every_throttled_operation_documents_429_with_retry_after() -> None:
    document = _document()
    documented = _document_operations(document)
    throttled = {
        operation_id
        for operation_id, operation in _by_id().items()
        if operation.throttle_objects
    }
    assert throttled

    for operation_id in throttled:
        response = _response(documented[operation_id], 429)
        assert response is not None, operation_id
        assert response["content"]["application/json"]["schema"] == {
            "$ref": ERROR_REF
        }, operation_id
        header = response["headers"]["Retry-After"]
        assert header["schema"]["type"] == "integer", operation_id


def test_unthrottled_operations_document_no_429() -> None:
    documented = _document_operations(_document())

    for operation_id in HEALTH_OPERATIONS:
        assert _response(documented[operation_id], 429) is None, operation_id


def test_document_with_429_is_valid_openapi() -> None:
    validate(Client().get("/api/v1/openapi.json").json())


class _Other(Schema):
    detail: str


def test_own_429_schema_on_a_throttled_operation_fails_the_document() -> None:
    throwaway = OpenNinjaAPI(urls_namespace=f"test-{uuid.uuid4().hex}")

    @throwaway.get(
        "/limited",
        response={200: None, 429: _Other},
        throttle=ClientIPThrottle("own_429"),
        operation_id="own_429",
    )
    def limited(request: HttpRequest) -> None:
        return None

    with pytest.raises(ImproperlyConfigured, match="own_429"):
        throwaway.get_openapi_schema(path_prefix="")


def test_unthrottled_operation_gets_no_429() -> None:
    throwaway = OpenNinjaAPI(urls_namespace=f"test-{uuid.uuid4().hex}")

    @throwaway.get("/free", response={200: None}, operation_id="free")
    def free(request: HttpRequest) -> None:
        return None

    document = throwaway.get_openapi_schema(path_prefix="")

    assert _response(_document_operations(document)["free"], 429) is None


# The 503 of a throttle whose cache does not answer (#933)


def test_every_throttled_or_partner_operation_documents_503_with_retry_after() -> None:
    documented = _document_operations(_document())
    counted = {
        operation_id
        for operation_id, operation in _by_id().items()
        if operation.throttle_objects or _is_partner(operation)
    }
    assert len(counted) > 100

    for operation_id in counted:
        response = _response(documented[operation_id], 503)
        assert response is not None, operation_id
        assert response["content"]["application/json"]["schema"] == {
            "$ref": ERROR_REF
        }, operation_id
        header = response["headers"]["Retry-After"]
        assert header["schema"]["type"] == "integer", operation_id
        assert "`unavailable`" in response["description"], operation_id


def test_health_checks_document_no_retry_after() -> None:
    documented = _document_operations(_document())

    assert _response(documented["health_live"], 503) is None
    ready = _response(documented["health_ready"], 503)
    assert ready is not None
    assert "headers" not in ready


def _throwaway_with_503(schema: Any, **options: Any) -> OpenNinjaAPI:
    throwaway = OpenNinjaAPI(urls_namespace=f"test-{uuid.uuid4().hex}")

    @throwaway.get(
        "/limited",
        response={200: None, 503: schema},
        throttle=ClientIPThrottle("own_503"),
        operation_id="own_503",
        **options,
    )
    def limited(request: HttpRequest) -> None:
        return None

    return throwaway


def test_an_operations_own_503_keeps_its_description() -> None:
    own = {"responses": {503: {"description": "The made-up storage failed"}}}
    throwaway = _throwaway_with_503(ErrorResponse, openapi_extra=own)

    document = throwaway.get_openapi_schema(path_prefix="")

    response = _response(_document_operations(document)["own_503"], 503)
    assert response is not None
    assert response["description"].startswith("The made-up storage failed. Code `")
    assert "`error`" in response["description"]
    assert "`unavailable`" in response["description"]
    assert "Retry-After" in response["headers"]


def test_own_503_schema_on_a_throttled_operation_fails_the_document() -> None:
    with pytest.raises(ImproperlyConfigured, match="own_503"):
        _throwaway_with_503(_Other).get_openapi_schema(path_prefix="")
