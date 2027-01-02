"""With Valkey down, an AI assistant gets the 503 a platform gets (#933,
#942).

An assistant sends no client secret, so the endpoints' limit is the first
thing between a stranger and the database. When the cache cannot count, the
request is refused before the client, the code, or the token is looked at:
no limit is skipped, and nothing is stored, used up, or ended. Made-up data
only.
"""

from collections.abc import Callable
from typing import Any

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.tests.factories import UserFactory
from apps.partners.models import LinkRequest, PartnerApplication
from apps.partners.tests.assistant_flow import (
    REVOKE_URL,
    SCOPE,
    AccessToken,
    Grant,
    RefreshToken,
    exchange,
    live_tokens,
    post,
    refresh,
    stored_code,
    stored_tokens,
)
from apps.partners.tests.factories import LINKING_REDIRECT_URI, assistant_application
from apps.partners.tests.linking_flow import TOKEN_URL, authorize_url, signed_in
from config.tests.broken_cache import FAULTS, Fault, broken_cache
from config.throttling import DAY, FixedWindowThrottle

pytestmark = pytest.mark.django_db

UNAVAILABLE = {
    "code": "unavailable",
    "message": "The service is not available right now. Try again later.",
    "errors": [],
}
CODE_GRANT = {
    "grant_type": "authorization_code",
    "redirect_uri": LINKING_REDIRECT_URI,
    "code_verifier": "x" * 43,
}

type Send = Callable[[], Any]

faults = pytest.mark.parametrize("fault", FAULTS)


@pytest.fixture
def assistant() -> PartnerApplication:
    return assistant_application()


def _rows() -> list[Any]:
    return [
        list(model.objects.order_by("pk").values())
        for model in (Grant, AccessToken, RefreshToken, LinkRequest)
    ]


def _assert_unavailable(response: Any) -> None:
    assert response.status_code == 503, response.content
    assert response.json() == UNAVAILABLE
    assert response["Retry-After"] == "30"
    assert response["Cache-Control"] == "no-store"


def _requests(assistant: PartnerApplication) -> dict[str, Send]:
    code, verifier = stored_code(assistant)
    _, to_refresh = stored_tokens(assistant)
    _, to_revoke = stored_tokens(assistant)
    browser = signed_in(UserFactory.create())
    url = authorize_url(assistant, scope=SCOPE)
    return {
        "exchange": lambda: exchange(assistant, code, verifier),
        "refresh": lambda: refresh(assistant, to_refresh),
        "revoke": lambda: post(assistant, REVOKE_URL, token=to_revoke),
        "authorize": lambda: browser.get(url),
    }


@faults
@pytest.mark.parametrize(
    ("name", "status"),
    [("exchange", 200), ("refresh", 200), ("revoke", 200), ("authorize", 302)],
)
def test_an_assistants_request_answers_503_and_works_once_the_cache_is_back(
    name: str,
    status: int,
    fault: Fault,
    assistant: PartnerApplication,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    send = _requests(assistant)[name]
    before = _rows()

    with (
        broken_cache(fault, settings, monkeypatch) as commands,
        CaptureQueriesContext(
            connection,
        ) as queries,
    ):
        response = send()

    _assert_unavailable(response)
    assert len(commands) == 1
    assert [q for q in queries if "partners_partnerapplication" in q["sql"]] == []
    assert _rows() == before
    if name == "authorize":
        assert response["Referrer-Policy"] == "no-referrer"

    # The same code and tokens still work: the outage used nothing up.
    assert send().status_code == status


@faults
@pytest.mark.parametrize(
    ("data", "authorization"),
    [
        ({**CODE_GRANT, "code": "\x00"}, None),
        ({**CODE_GRANT, "code": "x", "client_id": "\x00"}, None),
        ({**CODE_GRANT, "code": "x", "resource": "https://["}, None),
        ({"grant_type": "client_credentials", "encoding": "nope"}, "Basic bTp4"),
        ({"grant_type": "client_credentials"}, "Basic \u00e9\u00e9\u00e9\u00e9"),
    ],
)
@pytest.mark.parametrize("url", [TOKEN_URL, REVOKE_URL])
def test_a_value_nobody_can_read_gets_the_503_and_then_its_refusal(
    url: str,
    data: dict[str, str],
    authorization: str | None,
    fault: Fault,
    assistant: PartnerApplication,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent = {"token": "made-up", **data}

    with broken_cache(fault, settings, monkeypatch) as commands:
        response = post(assistant, url, authorization=authorization, **sent)

    _assert_unavailable(response)
    assert len(commands) == 1
    assert post(assistant, url, authorization=authorization, **sent).status_code < 500


def test_only_a_live_code_or_token_passes_the_address_limit(
    assistant: PartnerApplication, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One minute for every request, however slow the test.
    monkeypatch.setattr(
        FixedWindowThrottle, "timer", staticmethod(lambda: float(20_833 * DAY + 30))
    )
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 2
    code, verifier = stored_code(assistant)
    _, raw = stored_tokens(assistant)
    _, kept = stored_tokens(assistant)
    assert exchange(assistant, "made-up", verifier).status_code == 400
    assert post(assistant, REVOKE_URL, token="made-up").status_code == 200
    before = live_tokens(assistant)

    refused = [
        exchange(assistant, "made-up", verifier),
        refresh(assistant, "made-up"),
        post(assistant, REVOKE_URL, token=raw),
        Client().get(authorize_url(assistant, scope=SCOPE)),
    ]

    assert [response.status_code for response in refused] == [429] * 4
    assert live_tokens(assistant) == before
    assert Grant.objects.count() == 1
    # A live one is the player's own, whatever the address sent (#943).
    assert exchange(assistant, code, verifier).status_code == 200
    assert refresh(assistant, kept).status_code == 200
