"""Which routes take an AI assistant's API token (issue #946, ADR 0159, ADR
0192).

Every live route is called with one: each operation of the API, hidden ones
included, each other route OPEN serves, and the admin. So a new route is
tested as soon as it exists, and one that takes the token without being on the
list fails here. The list itself is written out below, so a change to it is a
visible one. Made-up data only.
"""

import re
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from django.conf import settings
from django.contrib import admin
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.http import HttpRequest
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from ninja import NinjaAPI

from apps.partners.assistant_auth import (
    ASSISTANT_OPERATIONS,
    AssistantApiAuth,
    assistant_read_auth,
    check_assistant_operations,
)
from apps.partners.auth import PartnerAuth
from apps.partners.scopes import Scope
from apps.partners.tests.assistant_reads import PATHS, api_token, bearer
from apps.partners.tests.exchange_flow import player_account, player_token
from apps.partners.throttles import AppOrAssistantThrottle, assistant_read_throttle
from config.api import OpenNinjaAPI, api
from config.auth import account_auth
from config.tests.endpoint_access import (
    ANY,
    ApiOperation,
    _patterns,
    api_operations,
    http_routes,
)
from config.tests.test_endpoint_callers import PUBLIC
from config.throttling import account_throttle

LISTED = {
    "search_players",
    "get_player",
    "get_player_ratings",
    "list_player_rating_history",
    "list_player_matches",
    "list_my_memberships",
    "get_my_player_code",
}
OPERATIONS = api_operations()
OTHERS = sorted(OPERATIONS.keys() - LISTED)
WRITES = ("POST", "PUT", "PATCH", "DELETE")


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


# What an answer makes new for each request: a CSRF token, a CSP nonce, a
# passkey challenge, and the session that holds that challenge.
NEW_EACH_TIME = re.compile(
    rb'(name="csrfmiddlewaretoken" value=|data-csrf-token=|nonce='
    rb'|"challenge": |"session_token": )"[^"]+"'
)


def _send(method: str, path: str, raw: str | None) -> Any:
    """The answer to one request. No limit that another request used up
    decides it."""
    cache.clear()
    return Client(raise_request_exception=False).generic(
        method, path, headers={} if raw is None else bearer(raw)
    )


def _status(method: str, path: str, raw: str | None) -> int:
    return int(_send(method, path, raw).status_code)


def _answer(method: str, path: str, raw: str | None) -> tuple[int, str | None, bytes]:
    """The status, where it sends the caller, and the body."""
    response = _send(method, path, raw)
    body = b"".join(response) if response.streaming else response.content
    return (
        response.status_code,
        response.get("Location"),
        NEW_EACH_TIME.sub(rb"\1", body),
    )


def _call(found: ApiOperation, raw: str) -> int:
    path = re.sub(r"{[^}]+}", "made-up", found.path)
    return _status(found.operation.methods[0], path, raw)


# The list


def test_the_list_is_this_one() -> None:
    assert LISTED == ASSISTANT_OPERATIONS
    assert PATHS.keys() == LISTED


@pytest.mark.parametrize("operation_id", sorted(LISTED))
def test_a_listed_operation_reads_and_tries_the_session_first(
    operation_id: str,
) -> None:
    operation = OPERATIONS[operation_id].operation

    assert operation.methods == ["GET"]
    assert operation.auth_callbacks == assistant_read_auth
    assert operation.auth_callbacks[:-1] == account_auth
    [throttle] = operation.throttle_objects
    assert isinstance(throttle, AppOrAssistantThrottle)
    assert throttle.assistant[0] is assistant_read_throttle
    if operation_id != "search_players":
        assert throttle.app is account_throttle
        assert throttle.assistant == (assistant_read_throttle,)


# The API


@pytest.mark.django_db
def test_only_the_listed_operations_take_an_api_token() -> None:
    raw = api_token()
    answers = {name: _call(found, raw) for name, found in OPERATIONS.items()}

    past_sign_in = {name for name, status in answers.items() if status != 401}
    assert past_sign_in == LISTED | PUBLIC
    # So the token was live until the end.
    assert _call(OPERATIONS["get_my_player_code"], raw) == 200


@pytest.mark.django_db
def test_no_operation_takes_the_assistants_own_token() -> None:
    raw, _ = player_token()
    answers = {name: _call(found, raw) for name, found in OPERATIONS.items()}

    assert {name for name, status in answers.items() if status != 401} == PUBLIC


@pytest.mark.django_db
@pytest.mark.parametrize("operation_id", sorted(LISTED))
def test_a_listed_address_takes_no_other_method(operation_id: str) -> None:
    account = player_account()
    raw = api_token(account)
    path = PATHS[operation_id].format(code=account.player.public_code)
    assert _status("GET", path, raw) == 200

    with CaptureQueriesContext(connection) as queries:
        for method in (*WRITES, "HEAD", "OPTIONS", "TRACE", "MADE-UP"):
            assert _status(method, path, raw) in {401, 405}

    written = r"\s*(INSERT|UPDATE|DELETE)"
    assert not [q["sql"] for q in queries if re.match(written, q["sql"])]


# Every other route


def _other_routes() -> list[tuple[str, str]]:
    """Each route outside the API's operations as its method and a path to
    call, with the admin's and the API's own document and docs page. A route
    that answers any method is read and posted to."""
    routes = [route.split(" ", 1) for route in sorted(http_routes())]
    routes += [
        [ANY, path]
        for path, _ in _patterns(admin.site.get_urls(), f"/{settings.ADMIN_URL}")
    ]
    found = [
        (method, reverse(f"{api.urls_namespace}:{name}"))
        for name in ("openapi-json", "openapi-view")
        for method in ("GET", "POST")
    ]
    for method, path in routes:
        # "1" is a value that an integer and a text part both take. Django's
        # admin has a few paths that are regular expressions.
        path = re.sub(r"\(\?P{\w+}[^)]*\)", "1", path)
        path = re.sub(r"{[^}]+}", "1", path).replace("*", "made-up")
        path = re.sub(r"[\^$]", "", path)
        found += [
            (one, path) for one in (("GET", "POST") if method == ANY else [method])
        ]
    return found


@pytest.mark.django_db
def test_no_other_route_reads_the_token() -> None:
    """Each answers a request with the token like one without it: the same
    status, address, and body."""
    raw = api_token()
    routes = _other_routes()
    assert ("POST", "/oauth/exchange/") in routes
    assert ("GET", "/api/v1/openapi.json") in routes
    assert ("GET", "/api/v1/docs") in routes
    assert any(path.startswith(f"/{settings.ADMIN_URL}") for _, path in routes)
    assert len(routes) > 200

    differ = {
        f"{method} {path}"
        for method, path in routes
        if _answer(method, path, raw) != _answer(method, path, None)
    }

    assert differ == set()
    assert _call(OPERATIONS["get_my_player_code"], raw) == 200


# The check when the API loads


def _ok(request: HttpRequest) -> dict[str, bool]:
    return {"ok": True}


def _made_api(*left_out: str) -> NinjaAPI:
    """An API with the listed operations, but those ``left_out``."""
    target = OpenNinjaAPI(urls_namespace=f"test-assistants-{uuid.uuid4().hex}")
    for name in sorted(LISTED - set(left_out)):
        target.get(f"/{name}", auth=assistant_read_auth, operation_id=name)(_ok)
    return target


def test_the_list_as_it_is_passes() -> None:
    target = _made_api()
    target.get("/app", auth=account_auth, operation_id="made_up_app")(_ok)
    target.post("/app", auth=account_auth, operation_id="made_up_write")(_ok)

    check_assistant_operations(target)
    check_assistant_operations(api)


def _refused(target: NinjaAPI, name: str) -> None:
    with pytest.raises(ImproperlyConfigured, match=name):
        check_assistant_operations(target)


def test_an_operation_that_is_not_on_the_list_is_refused() -> None:
    target = _made_api()
    target.get("/new", auth=AssistantApiAuth(), operation_id="made_up_new")(_ok)

    _refused(target, "made_up_new")


def test_a_second_operation_with_a_listed_name_is_refused() -> None:
    target = _made_api()
    target.get("/second", auth=AssistantApiAuth(), operation_id="get_player")(_ok)

    _refused(target, "get_player")


def test_a_listed_operation_without_the_token_is_refused() -> None:
    target = _made_api("get_player")
    target.get("/get_player", auth=account_auth, operation_id="get_player")(_ok)

    _refused(target, "get_player")


@pytest.mark.parametrize("methods", [["POST"], ["GET", "POST"], ["HEAD"]])
def test_a_listed_operation_that_is_not_only_a_get_is_refused(
    methods: list[str],
) -> None:
    target = _made_api("get_player")
    target.api_operation(
        methods, "/get_player", auth=assistant_read_auth, operation_id="get_player"
    )(_ok)

    _refused(target, "get_player")


def test_a_listed_operation_that_partners_call_is_refused() -> None:
    target = _made_api("get_player")
    auth: list[Any] = [*assistant_read_auth, PartnerAuth(scopes=[Scope.RATINGS_READ])]
    target.get("/get_player", auth=auth, operation_id="get_player")(_ok)

    _refused(target, "get_player")


def test_a_subclass_counts_as_the_class() -> None:
    class Made(AssistantApiAuth):
        """A made-up subclass."""

    target = _made_api()
    target.get("/new", auth=Made(), operation_id="made_up_new")(_ok)

    _refused(target, "made_up_new")


# The document


def test_the_document_says_whose_the_token_is() -> None:
    document = api.get_openapi_schema()
    scheme = document["components"]["securitySchemes"]["AssistantApiAuth"]
    assert (scheme["type"], scheme["scheme"]) == ("http", "bearer")
    assert scheme["description"].startswith("OPEN's MCP server only.")

    takes = {
        operation["operationId"]
        for path in document["paths"].values()
        for operation in path.values()
        if {"AssistantApiAuth": []} in operation.get("security", [])
    }
    assert takes == LISTED
