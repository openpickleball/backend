"""The partner webhook operations (#84) over HTTP, at
/api/v1/partner/webhooks. Made-up data only."""

import json
import logging
from typing import TYPE_CHECKING, Any

import pytest
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.outbound_http.client import RefusalReason
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import approved_application, linking_application
from apps.public_ids.codes import CodeType, generate
from apps.webhooks import services
from apps.webhooks.models import WebhookEndpoint
from apps.webhooks.tests.factories import (
    URL,
    URL_MARKER,
    WebhookEndpointFactory,
    access_token,
)
from apps.webhooks.tests.resolver import FakeResolver
from config.api import api

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

BASE = "/api/v1/partner/webhooks"
BODY = {"url": URL, "events": ["match.confirmed"]}
# (method, path after BASE, body) of each operation on one endpoint.
ONE = [
    ("GET", "/{code}", None),
    ("PATCH", "/{code}", {"url": "https://other.example.com/hook"}),
    ("DELETE", "/{code}", None),
    ("POST", "/{code}/rotate-secret", None),
    ("POST", "/{code}/test", {"type": "match.confirmed"}),
]
EVERY = [("POST", "", BODY), ("GET", "", None), *ONE]


def _call(token: str, method: str, path: str = "", body: object = None) -> "Response":
    return Client().generic(
        method,
        f"{BASE}{path}",
        "" if body is None else json.dumps(body),
        content_type="application/json",
        headers={"Authorization": f"Bearer {token}"},
    )


def _errors(response: "Response") -> list[tuple[str, str]]:
    return [(item["field"], item["code"]) for item in response.json()["errors"]]


@pytest.fixture
def application() -> PartnerApplication:
    return approved_application()


@pytest.fixture
def token(application: PartnerApplication) -> str:
    return access_token(application)


@pytest.fixture
def endpoint(application: PartnerApplication) -> WebhookEndpoint:
    return WebhookEndpointFactory.create(application=application)


# Who may call


@pytest.mark.parametrize(("method", "path", "body"), EVERY)
def test_a_token_without_the_scope_gets_403(
    method: str, path: str, body: object, endpoint: WebhookEndpoint
) -> None:
    raw = access_token(endpoint.application, "ratings:read matches:write")

    response = _call(raw, method, path.format(code=endpoint.public_code), body)

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"


@pytest.mark.parametrize(("method", "path", "body"), EVERY)
def test_a_players_token_never_reaches_them(
    method: str, path: str, body: object
) -> None:
    application = linking_application()
    endpoint = WebhookEndpointFactory.create(application=application)
    raw = access_token(
        application, "profile:read webhooks:manage", user=UserFactory.create()
    )

    response = _call(raw, method, path.format(code=endpoint.public_code), body)

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"
    assert WebhookEndpoint.objects.count() == 1


@pytest.mark.parametrize(("method", "path", "body"), ONE)
def test_another_applications_an_unknown_and_a_malformed_code_look_the_same(
    method: str,
    path: str,
    body: object,
    endpoint: WebhookEndpoint,
    webhook_resolver: FakeResolver,
) -> None:
    raw = access_token(approved_application())
    codes = [
        endpoint.public_code,
        generate(CodeType.WEBHOOK_ENDPOINT),
        generate(CodeType.PLAYER),
        "not-a-code",
    ]

    answers = [_call(raw, method, path.format(code=code), body) for code in codes]

    assert {answer.status_code for answer in answers} == {404}
    assert len({answer.content for answer in answers}) == 1
    assert webhook_resolver.checked == []
    stored = WebhookEndpoint.objects.get()
    assert (stored.url, stored.secret) == (endpoint.url, endpoint.secret)


def test_a_refused_url_on_anothers_endpoint_is_still_a_404(
    endpoint: WebhookEndpoint,
) -> None:
    raw = access_token(approved_application())

    for code in (endpoint.public_code, generate(CodeType.WEBHOOK_ENDPOINT)):
        response = _call(raw, "PATCH", f"/{code}", {"url": "http://127.0.0.1/"})
        assert response.status_code == 404


def test_a_suspension_during_the_request_answers_as_a_later_request_would(
    endpoint: WebhookEndpoint, token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rotate = services.rotate_secret

    def suspended_first(application: PartnerApplication, code: str) -> Any:
        PartnerApplication.objects.filter(pk=application.pk).update(
            suspended_at=timezone.now()
        )
        return rotate(application, code)

    monkeypatch.setattr(services, "rotate_secret", suspended_first)
    path = f"/{endpoint.public_code}/rotate-secret"

    during = _call(token, "POST", path)
    after = _call(token, "POST", path)

    assert during.status_code == after.status_code == 401
    assert during.content == after.content
    assert during["WWW-Authenticate"] == after["WWW-Authenticate"]


def test_a_scope_lost_during_the_request_is_a_403(
    endpoint: WebhookEndpoint, token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(services, "scopes_for", lambda application: frozenset())

    response = _call(token, "DELETE", f"/{endpoint.public_code}")

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"
    assert "webhooks:manage" in response["WWW-Authenticate"]


# Create, read, list


def test_create_answers_the_endpoint_with_its_secret_once(token: str) -> None:
    response = _call(
        token, "POST", "", {"url": URL, "events": ["match.deleted", "rating.updated"]}
    )

    assert response.status_code == 201
    assert "no-store" in response["Cache-Control"]
    body = response.json()
    stored = WebhookEndpoint.objects.get()
    assert body.pop("created_at")
    assert body == {
        "code": stored.public_code,
        "url": URL,
        "events": ["rating.updated", "match.deleted"],
        "active": True,
        "disabled_at": None,
        "disabled_by_open": False,
        "previous_secret_expires_at": None,
        "secret": stored.secret,
    }


def test_the_list_holds_the_applications_own_endpoints_oldest_first(
    application: PartnerApplication, token: str
) -> None:
    mine = [WebhookEndpointFactory.create(application=application) for _ in range(2)]
    WebhookEndpointFactory.create()

    with CaptureQueriesContext(
        connection,
    ) as queries:
        response = _call(token, "GET")

    assert response.status_code == 200
    assert [item["code"] for item in response.json()] == [
        endpoint.public_code for endpoint in mine
    ]
    assert all("secret" not in item for item in response.json())
    assert sum("webhooks_webhookendpoint" in q["sql"] for q in queries) == 1


def test_get_answers_one_endpoint_without_its_secret(
    endpoint: WebhookEndpoint, token: str
) -> None:
    response = _call(token, "GET", f"/{endpoint.public_code}")

    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert response.json()["url"] == URL
    assert "secret" not in response.json()


# The URL


REFUSED_URLS = [
    "http://hooks.example.com/open",
    "https://user:made-up@hooks.example.com/open",
    "https://hooks.example.com:8443/open",
    "https://10.0.0.8/open",
    "https://127.0.0.1/open",
    "https://169.254.169.254/latest/meta-data",
    "https://[::1]/open",
    "https://2130706433/open",
    "https://private.example.com/open",
    "https://missing.example.com/open",
    "https://hooks.example.com/" + "a" * 2048,
    "https://hooks.example.com/\ud800",
    "https://hooks.example.com/\x00",
    "https://hooks.example.com/a\r\nX-Made-Up: 1",
    " https://hooks.example.com/open",
    "https://hooks.example.com/open#part",
    "https://hooks.example.com/open#",
    "https://[hooks.example.com/open",
    "https://hooks.example.com:port/open",
    "not a url",
    "",
    None,
    7,
    ["https://hooks.example.com/open"],
]


@pytest.mark.parametrize("url", REFUSED_URLS)
@pytest.mark.parametrize("method", ["POST", "PATCH"])
def test_every_refused_url_gets_one_answer(
    method: str,
    url: object,
    endpoint: WebhookEndpoint,
    token: str,
    webhook_resolver: FakeResolver,
) -> None:
    webhook_resolver.refused_hosts = {
        "private.example.com": RefusalReason.ADDRESS,
        "missing.example.com": RefusalReason.DNS,
    }
    path = "" if method == "POST" else f"/{endpoint.public_code}"

    response = _call(token, method, path, {**BODY, "url": url})

    assert response.status_code == 422
    assert response.json() == {
        "code": "validation_error",
        "message": "The request is not valid.",
        "errors": [
            {
                "field": "body.url",
                "code": "webhook_url",
                "message": services.INVALID_URL_MESSAGE,
            }
        ],
    }
    stored = WebhookEndpoint.objects.get()
    assert (stored.url, stored.events) == (URL, endpoint.events)


def test_a_url_of_the_longest_length_is_taken(token: str) -> None:
    url = "https://hooks.example.com/".ljust(services.URL_MAX_LENGTH, "a")

    assert _call(token, "POST", "", {**BODY, "url": url}).status_code == 201


# The events and the active flag


@pytest.mark.parametrize(
    ("events", "code"),
    [
        ([], "too_short"),
        (["match.confirmed", "match.confirmed"], "invalid"),
        (["match.voided"], "invalid_choice"),
        ([["match.confirmed"]], "invalid_choice"),
        ("match.confirmed", "invalid"),
        (None, "invalid"),
    ],
)
@pytest.mark.parametrize("method", ["POST", "PATCH"])
def test_refused_events(
    method: str, events: object, code: str, endpoint: WebhookEndpoint, token: str
) -> None:
    path = "" if method == "POST" else f"/{endpoint.public_code}"

    response = _call(token, method, path, {"url": URL, "events": events})

    assert response.status_code == 422
    assert _errors(response) == [("body.events", code)]
    assert "match.voided" not in response.content.decode()


def test_create_needs_a_url_and_events(token: str) -> None:
    response = _call(token, "POST", "", {})

    assert response.status_code == 422
    assert _errors(response) == [("body.url", "missing"), ("body.events", "missing")]


@pytest.mark.parametrize("active", [None, "false", 0])
def test_active_is_a_json_boolean(
    active: object, endpoint: WebhookEndpoint, token: str
) -> None:
    response = _call(token, "PATCH", f"/{endpoint.public_code}", {"active": active})

    assert response.status_code == 422
    assert _errors(response) == [("body.active", "invalid")]


# Update, delete, rotate


def test_patch_changes_only_what_is_given(
    endpoint: WebhookEndpoint, token: str
) -> None:
    off = _call(token, "PATCH", f"/{endpoint.public_code}", {"active": False})

    assert off.status_code == 200
    assert off.json()["active"] is False
    assert off.json()["disabled_at"] is not None
    assert off.json()["disabled_by_open"] is False
    assert off.json()["url"] == URL
    assert "secret" not in off.json()

    on = _call(
        token,
        "PATCH",
        f"/{endpoint.public_code}",
        {"active": True, "events": ["rating.updated"]},
    )

    assert on.json()["active"] is True
    assert on.json()["disabled_at"] is None
    assert on.json()["events"] == ["rating.updated"]


def test_a_partner_sees_that_open_turned_an_endpoint_off_and_turns_it_on(
    endpoint: WebhookEndpoint, token: str
) -> None:
    WebhookEndpoint.objects.update(disabled_at=timezone.now(), disabled_by_open=True)
    path = f"/{endpoint.public_code}"

    for shown in (_call(token, "GET", path).json(), _call(token, "GET").json()[0]):
        assert shown["active"] is False
        assert shown["disabled_by_open"] is True
        assert shown["disabled_at"] is not None

    on = _call(token, "PATCH", path, {"active": True})

    assert on.json()["active"] is True
    assert on.json()["disabled_by_open"] is False
    assert on.json()["disabled_at"] is None


def test_an_empty_patch_changes_nothing(endpoint: WebhookEndpoint, token: str) -> None:
    response = _call(token, "PATCH", f"/{endpoint.public_code}", {})

    assert response.status_code == 200
    assert not AuditEvent.objects.exists()


def test_delete_answers_204_and_then_404(endpoint: WebhookEndpoint, token: str) -> None:
    path = f"/{endpoint.public_code}"

    first = _call(token, "DELETE", path)

    assert (first.status_code, first.content) == (204, b"")
    assert _call(token, "DELETE", path).status_code == 404
    assert _call(token, "GET", path).status_code == 404


def test_rotate_answers_a_new_secret_and_when_the_old_one_ends(
    endpoint: WebhookEndpoint, token: str
) -> None:
    response = _call(token, "POST", f"/{endpoint.public_code}/rotate-secret")

    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    body = response.json()
    stored = WebhookEndpoint.objects.get()
    assert body["secret"] == stored.secret != endpoint.secret
    assert body["previous_secret_expires_at"] is not None
    assert endpoint.secret not in response.content.decode()


@override_settings(WEBHOOK_ENDPOINTS_PER_APPLICATION=1)
def test_past_the_limit_is_a_409_with_its_own_code(
    endpoint: WebhookEndpoint, token: str
) -> None:
    response = _call(token, "POST", "", BODY)

    assert response.status_code == 409
    assert response.json()["code"] == "webhook_endpoint_limit"
    # A delete makes room.
    _call(token, "DELETE", f"/{endpoint.public_code}")
    assert _call(token, "POST", "", BODY).status_code == 201


# The lookups: few, and only for who may make them


def _refused(response: "Response") -> bool:
    if response.status_code != 429:
        return False
    assert response.json()["code"] == "throttled"
    assert int(response["Retry-After"]) >= 1
    return True


def _other_url(number: int) -> dict[str, str]:
    return {"url": f"https://other.example.com/{number}"}


@override_settings(WEBHOOK_ENDPOINTS_PER_APPLICATION=1)
def test_an_application_at_its_limit_resolves_and_counts_nothing(
    endpoint: WebhookEndpoint, token: str, webhook_resolver: FakeResolver
) -> None:
    for _ in range(7):
        assert _call(token, "POST", "", BODY).status_code == 409

    assert webhook_resolver.checked == []


@override_settings(API_WEBHOOK_URL_CHECK_THROTTLE_PER_MINUTE=2)
def test_creates_and_url_changes_share_one_budget_of_lookups(
    endpoint: WebhookEndpoint, token: str, webhook_resolver: FakeResolver
) -> None:
    path = f"/{endpoint.public_code}"

    assert _call(token, "POST", "", BODY).status_code == 201
    assert _call(token, "PATCH", path, _other_url(1)).status_code == 200
    assert _refused(_call(token, "POST", "", BODY))
    assert _refused(_call(token, "PATCH", path, _other_url(2)))

    assert len(webhook_resolver.checked) == 2
    assert WebhookEndpoint.objects.count() == 2
    # Nothing else is limited by it.
    assert (
        _call(token, "PATCH", path, {**_other_url(1), "active": False}).status_code
        == 200
    )
    assert _call(token, "POST", f"{path}/rotate-secret").status_code == 200
    # Another application has its own budget.
    other = access_token(approved_application())
    assert _call(other, "POST", "", BODY).status_code == 201


@override_settings(API_WEBHOOK_URL_CHECK_THROTTLE_PER_DAY=1)
def test_the_day_limits_lookups_too(token: str) -> None:
    assert _call(token, "POST", "", BODY).status_code == 201
    assert _refused(_call(token, "POST", "", BODY))


@override_settings(API_WEBHOOK_URL_CHECK_THROTTLE_PER_MINUTE=1)
def test_a_refused_name_counts(token: str, webhook_resolver: FakeResolver) -> None:
    webhook_resolver.refused_hosts["hooks.example.com"] = RefusalReason.DNS

    assert _call(token, "POST", "", BODY).status_code == 422
    assert _refused(_call(token, "POST", "", BODY))


@override_settings(API_WEBHOOK_URL_CHECK_THROTTLE_PER_MINUTE=1)
def test_a_request_that_resolves_nothing_is_not_counted(
    endpoint: WebhookEndpoint, token: str
) -> None:
    other = approved_application()
    theirs = WebhookEndpointFactory.create(application=other)
    for code in (theirs.public_code, generate(CodeType.WEBHOOK_ENDPOINT), "nope"):
        assert _call(token, "PATCH", f"/{code}", _other_url(1)).status_code == 404
    for url in (
        "http://a.example.com/",
        "https://10.0.0.8/",
        "https://a.example.com/#b",
    ):
        assert _call(token, "POST", "", {**BODY, "url": url}).status_code == 422
    # An address needs no lookup.
    literal = {"url": "https://93.184.215.14/"}
    assert _call(token, "PATCH", f"/{endpoint.public_code}", literal).status_code == 200

    assert _call(token, "POST", "", BODY).status_code == 201
    # Once the budget is used, a code the caller does not own is still a 404.
    assert _refused(_call(token, "POST", "", BODY))
    path = f"/{theirs.public_code}"
    assert _call(token, "PATCH", path, _other_url(2)).status_code == 404


# Secrets and URLs stay where they belong


def test_no_secret_or_url_leaves_its_one_answer(
    token: str, caplog: pytest.LogCaptureFixture, webhook_resolver: FakeResolver
) -> None:
    caplog.set_level(logging.DEBUG)
    webhook_resolver.refused_hosts["refused.example.com"] = RefusalReason.ADDRESS
    refused = {**BODY, "url": f"https://refused.example.com/{URL_MARKER}"}

    created = _call(token, "POST", "", BODY)
    path = f"/{created.json()['code']}"
    rotated = _call(token, "POST", f"{path}/rotate-secret")
    secrets = {created.json()["secret"], rotated.json()["secret"]}
    assert len(secrets) == 2

    owners = [
        _call(token, "GET", path),
        _call(token, "GET"),
        _call(token, "PATCH", path, {"active": False}),
    ]
    errors = [
        _call(token, "POST", "", refused),
        _call(token, "PATCH", path, refused),
        _call(token, "POST", "", {**BODY, "events": [URL_MARKER]}),
        _call(token, "POST", "", {**BODY, "url": [URL_MARKER]}),
    ]
    _call(token, "DELETE", path)

    assert all(answer.status_code == 200 for answer in owners)
    assert all(answer.status_code == 422 for answer in errors)
    assert created.json()["secret"] not in rotated.content.decode()
    for answer in [*owners, *errors]:
        assert not any(secret in answer.content.decode() for secret in secrets)
    events = list(AuditEvent.objects.values("action", "before", "after", "reason"))
    assert len(events) == 4
    kept = "\n".join(
        [
            *(answer.content.decode() for answer in errors),
            json.dumps(events),
            caplog.text,
            *(repr(vars(record)) for record in caplog.records),
        ]
    )
    for marker in (URL_MARKER, *secrets):
        assert marker not in kept


def test_the_schemas_keep_secrets_and_urls_out_of_their_repr() -> None:
    from apps.webhooks.schemas import (
        WebhookEndpointCreateIn,
        WebhookEndpointUpdateIn,
        secret_out,
    )

    endpoint = WebhookEndpointFactory.create()
    shown = [
        WebhookEndpointCreateIn.model_validate(BODY),
        WebhookEndpointUpdateIn.model_validate(BODY),
        secret_out(services.IssuedSecret(endpoint, endpoint.secret)),
    ]

    for schema in shown:
        assert URL_MARKER not in repr(schema)
        assert endpoint.secret not in repr(schema)


# The document


def test_the_document_lists_the_seven_operations() -> None:
    paths = api.get_openapi_schema(path_prefix="/api/v1/")["paths"]
    found = {
        operation["operationId"]: operation
        for path, methods in paths.items()
        if path.startswith(BASE)
        for operation in methods.values()
    }

    assert set(found) == {
        "create_webhook_endpoint",
        "list_webhook_endpoints",
        "get_webhook_endpoint",
        "update_webhook_endpoint",
        "delete_webhook_endpoint",
        "rotate_webhook_secret",
        "send_webhook_test_event",
    }
    for operation in found.values():
        assert operation["security"] == [{"PartnerAuth": ["webhooks:manage"]}]
        assert 429 in operation["responses"]
    assert "signed `POST`" in found["create_webhook_endpoint"]["description"]
    for operation in found.values():
        assert "send events yet" not in operation["description"]
