"""Where OPEN notes a refusal, outside the sign-in views (#816, ADR 0165).
``test_security_counts.py`` tests the counter itself, and the accounts tests
the sign-in views. Made-up data only."""

import ast
import logging
import secrets
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.core.cache import cache
from django.db import DatabaseError
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.tests.factories import UserFactory
from apps.outbound_http import client as outbound
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approved_application,
    linking_application,
)
from apps.partners.views import oauth_endpoint_throttle
from apps.webhooks import services as webhook_services
from apps.webhooks.tests.factories import WebhookEndpointFactory
from config import celery_app, health, security_counts
from config.security_counts import REASONS, Kind
from config.tests.counted_tasks import NAME, made_up_counted_task
from config.tests.counted_tasks import run as run_task
from config.tests.counter_store import CounterStore
from config.throttling import AccountThrottle

pytestmark = pytest.mark.django_db

READY = "/api/v1/health/ready"
TOKEN = "/oauth/token/"
SECRET = "made-up-client-secret-for-tests-only"
ACCOUNT_LIMITS = {
    "login",
    "login_failed",
    "signup",
    "reset_password",
    "reset_password_from_key",
    "confirm_email",
    "reauthenticate",
    "change_password",
    "manage_email",
    "change_sign_in_method",
    "provider_callback",
    "webauthn_login",
}


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    cache.clear()
    security_counts.forget()
    yield
    cache.clear()
    security_counts.forget()


# The marks


def test_od23_the_readiness_check_marks_the_hour(
    client: Client, counter_store: CounterStore
) -> None:
    assert client.get(READY).status_code == 200

    assert counter_store.refusals() == {"ticks": 1}


def test_a_failed_readiness_check_marks_the_hour_too(
    client: Client, counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down() -> bool:
        raise DatabaseError

    monkeypatch.setattr(health, "_check_database", down)

    assert client.get(READY).status_code == 503

    assert counter_store.refusals() == {"ticks": 1}


def test_a_quiet_request_writes_nothing(
    client: Client, counter_store: CounterStore
) -> None:
    assert client.get("/api/v1/health/live").status_code == 200

    assert counter_store.calls == 0


# Tasks


def _refuse_outbound() -> None:
    with pytest.raises(outbound.DestinationRefused):
        outbound.request("GET", "http://example.org/")


def test_a_task_writes_after_its_end(
    counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    during: list[int] = []

    def refuse(*args: Any, **kwargs: Any) -> str:
        _refuse_outbound()
        during.append(counter_store.calls)
        return "ok"

    monkeypatch.setattr(made_up_counted_task, "run", refuse)

    run_task()

    assert during == [0]
    assert counter_store.refusals() == {"outbound:scheme": 1}


def test_a_task_that_fails_still_counts(
    counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> str:
        outbound.request("GET", "http://example.org/")
        return "ok"

    monkeypatch.setattr(made_up_counted_task, "run", refuse)
    logging.getLogger("celery.app.trace").disabled = True
    try:
        run_task()
    finally:
        logging.getLogger("celery.app.trace").disabled = False

    assert counter_store.refusals() == {"outbound:scheme": 1}


def test_an_eager_task_leaves_the_requests_notes_alone(
    counter_store: CounterStore,
) -> None:
    security_counts.begin()
    security_counts.note(Kind.FAILED_SIGN_INS)
    celery_app.tasks[NAME].apply()
    security_counts.note(Kind.FAILED_SIGN_INS)

    assert counter_store.calls == 0
    security_counts.finish()
    assert counter_store.refusals() == {"failed_sign_ins": 2}


# Outbound requests


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("http://example.org/", "scheme"),
        ("https://user@example.org/", "credentials"),
        ("https://example.org:1/", "port"),
        ("https://127.0.0.1/", "address"),
        ("https://[::1]/", "address"),
        ("https://0x7f.1/", "ip_literal_form"),
        ("https://a_b/", "host"),
        ("https://example.org/a b", "syntax"),
    ],
)
def test_a_refused_outbound_request_counts_once(
    url: str, reason: str, counter_store: CounterStore
) -> None:
    with pytest.raises(outbound.DestinationRefused):
        outbound.request("GET", url)

    assert counter_store.refusals() == {f"outbound:{reason}": 1}


# Throttles


def test_a_throttle_counts_each_refusal_by_its_scope(
    counter_store: CounterStore, settings: Any
) -> None:
    settings.API_ACCOUNT_THROTTLE_PER_MINUTE = 1
    throttle = AccountThrottle("account")
    throttle.timer = lambda: 1_800_000_000.0
    request: Any = SimpleNamespace(auth=SimpleNamespace(pk=5101), META={})
    cache.clear()

    answers = [throttle.allow_request(request) for _ in range(3)]

    assert answers == [True, False, False]
    assert throttle.wait() == 60
    assert counter_store.refusals() == {"rate_limited:account": 2}
    # The limits' keys stay as they were.
    assert {key.split(":", 2)[2] for key in cache._cache} == {  # type: ignore[attr-defined]
        "throttle:account:minute:5101:30000000",
        "throttle:account:day:5101:20833",
    }


def _scopes_in_the_code() -> set[str]:
    """The scope of every throttle: the text given to a ``...Throttle(...)``,
    or to ``super().__init__`` in such a class."""
    found = set()

    def text(call: ast.Call) -> None:
        if call.args and isinstance(call.args[0], ast.Constant):
            found.add(str(call.args[0].value))

    root = Path(django_settings.BASE_DIR)
    for folder in ("apps", "config"):
        for path in (root / folder).rglob("*.py"):
            if "tests" in path.parts:
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    if node.func.id.endswith("Throttle"):
                        text(node)
                elif isinstance(node, ast.ClassDef) and node.name.endswith("Throttle"):
                    for inner in ast.walk(node):
                        if (
                            isinstance(inner, ast.Call)
                            and isinstance(inner.func, ast.Attribute)
                            and inner.func.attr == "__init__"
                        ):
                            text(inner)
    return found


def test_od2_every_throttle_has_its_label() -> None:
    scopes = _scopes_in_the_code()

    assert {"account", "oauth", "organizer_verification_check"} <= scopes
    assert scopes | ACCOUNT_LIMITS | {"other"} == set(REASONS[Kind.RATE_LIMITED])


# Partner tokens


def _access_token(application: PartnerApplication | None, **values: Any) -> str:
    raw = secrets.token_urlsafe(32)
    token = get_access_token_model()(
        application=application,
        **{
            "scope": "matches:read",
            "expires": timezone.now() + timedelta(hours=1),
            **values,
        },
    )
    set_token_value(token, raw)
    token.save()
    return raw


def _read_matches(raw: str) -> int:
    response = Client().get(
        "/api/v1/partner/matches", headers={"Authorization": f"Bearer {raw}"}
    )
    return response.status_code


def test_a_refused_access_token_counts_by_its_reason(
    counter_store: CounterStore,
) -> None:
    application = approved_application()
    unapproved = PartnerApplicationFactory.create()
    inactive = UserFactory.create(is_active=False)
    hour_ago = timezone.now() - timedelta(hours=1)
    cases = [
        ("made-up-unknown-token", 401, "invalid_token"),
        (_access_token(application, expires=hour_ago), 401, "invalid_token"),
        (_access_token(unapproved), 401, "not_approved"),
        (
            _access_token(linking_application(), user=inactive),
            401,
            "account_or_client",
        ),
        (_access_token(application, scope="ratings:read"), 403, "insufficient_scope"),
    ]
    for raw, status, reason in cases:
        counter_store.hashes.clear()
        assert _read_matches(raw) == status
        assert counter_store.refusals() == {f"partner_tokens:{reason}": 1}


@pytest.mark.parametrize(
    ("error", "status", "reason"),
    [
        (webhook_services.ApplicationNotApproved, 401, "not_approved"),
        (webhook_services.ScopeLost, 403, "insufficient_scope"),
    ],
)
def test_an_application_that_loses_access_meanwhile_counts_the_same(
    error: type[Exception],
    status: int,
    reason: str,
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def lost(*args: Any, **kwargs: Any) -> None:
        raise error

    monkeypatch.setattr(webhook_services, "get_endpoint", lost)
    raw = _access_token(approved_application(), scope="webhooks:manage")

    response = Client().get(
        f"/api/v1/partner/webhooks/{WebhookEndpointFactory.create().public_code}",
        headers={"Authorization": f"Bearer {raw}"},
    )

    assert response.status_code == status, response.content
    assert counter_store.refusals() == {f"partner_tokens:{reason}": 1}


def test_a_good_token_and_no_token_count_nothing(
    client: Client, counter_store: CounterStore
) -> None:
    assert client.get("/api/v1/partner/matches").status_code == 401
    assert _read_matches(_access_token(approved_application())) != 401

    assert counter_store.refusals() == {}


@pytest.mark.parametrize(
    ("data", "error"),
    [
        ({"client_secret": "wrong"}, "invalid_client"),
        ({"scope": "made:up"}, "invalid_scope"),
        ({"grant_type": "authorization_code"}, "invalid_request"),
        ({"grant_type": "implicit"}, "unsupported_grant_type"),
    ],
)
def test_a_refused_token_request_counts_by_its_error(
    client: Client, data: dict[str, str], error: str, counter_store: CounterStore
) -> None:
    application = approved_application(client_secret=SECRET)
    sent = {
        "grant_type": "client_credentials",
        "client_id": application.client_id,
        "client_secret": SECRET,
        "scope": "matches:read",
        **data,
    }

    response = client.post(TOKEN, sent)

    assert response.status_code >= 400
    assert response.json()["error"] == error
    assert counter_store.refusals() == {f"partner_tokens:{error}": 1}


def test_another_error_of_the_token_endpoint_counts_as_other(
    client: Client, counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from django.http import JsonResponse
    from oauth2_provider.views import TokenView

    monkeypatch.setattr(
        TokenView,
        "post",
        lambda *a, **k: JsonResponse({"error": "made up"}, status=400),
    )
    client.post(TOKEN, {})

    assert counter_store.refusals() == {"partner_tokens:other": 1}


def test_a_token_request_over_the_limit_is_a_limit(
    client: Client, counter_store: CounterStore, settings: Any
) -> None:
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 0

    assert client.post(TOKEN, {}).status_code == 429

    assert oauth_endpoint_throttle.scope == "oauth"
    assert counter_store.refusals() == {"rate_limited:oauth": 1}


def test_a_wrong_method_refuses_no_token(
    client: Client, counter_store: CounterStore
) -> None:
    assert client.get(TOKEN).status_code == 405

    assert counter_store.refusals() == {}


# Admin visits


def test_an_account_that_is_not_staff_counts(
    client: Client, counter_store: CounterStore
) -> None:
    client.force_login(UserFactory.create())

    assert client.get(reverse("admin:index")).status_code == 404
    assert client.get(reverse("admin:login")).status_code == 404

    assert counter_store.refusals() == {"admin_visits:not_staff": 2}


def test_staff_without_two_factor_counts(
    client: Client, counter_store: CounterStore
) -> None:
    client.force_login(UserFactory.create(is_staff=True, mfa=False))

    assert client.get(reverse("admin:login")).status_code == 403

    assert counter_store.refusals() == {"admin_visits:no_second_factor": 1}


def test_staff_without_the_permission_counts(
    client: Client, counter_store: CounterStore
) -> None:
    client.force_login(UserFactory.create(is_staff=True, mfa=True))

    response = client.get(reverse("admin:accounts_user_changelist"))

    assert response.status_code == 403
    assert counter_store.refusals() == {"admin_visits:no_permission": 1}


def test_od4_a_session_that_ended_is_not_counted(
    client: Client, counter_store: CounterStore, settings: Any
) -> None:
    client.force_login(UserFactory.create(is_staff=True, mfa=True))
    settings.ADMIN_SESSION_SECONDS = -1
    page = reverse("admin:operations")

    assert client.get(page).status_code == 302
    refresh = {"HX-Request": "true", "X-Operations-Refresh": "true"}
    assert client.get(page, headers=refresh).status_code == 403

    assert counter_store.refusals() == {}


def test_a_page_that_opens_counts_nothing(
    client: Client, counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.force_login(UserFactory.create(is_staff=True, mfa=True))

    assert client.get(reverse("admin:index")).status_code == 200

    assert counter_store.refusals() == {}
