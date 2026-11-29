"""The token and revoke endpoints' per client IP throttle (issue #28).

``/oauth/token/`` and ``/oauth/revoke_token/`` share one budget per
client IP (``CLIENT_IP_HEADER``), with a minute and a day window, read
from settings on each request. Every request counts, refused ones
included. Past a limit: 429 with OPEN's ``ErrorResponse`` body, a whole
second ``Retry-After``, and ``Cache-Control: no-store``. The clock is
pinned mid-minute, so no test crosses a window edge.
"""

import base64
from typing import TYPE_CHECKING

import pytest
from django.test import Client, override_settings
from oauth2_provider.models import get_access_token_model

from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import approved_application
from config.throttling import DAY, FixedWindowThrottle

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()

TOKEN_URL = "/oauth/token/"
REVOKE_URL = "/oauth/revoke_token/"
SECRET = "made-up-client-secret-for-tests-only"
# 08:00:30 UTC on a made-up day: 30 seconds into a minute.
PINNED_NOW = float(20_833 * DAY + 8 * 3_600 + 30)
THROTTLED = {
    "code": "throttled",
    "message": "Too many requests.",
    "errors": [],
}


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: PINNED_NOW))


@pytest.fixture
def application() -> PartnerApplication:
    return approved_application(client_secret=SECRET)


def _basic(application: PartnerApplication, secret: str = SECRET) -> str:
    pair = f"{application.client_id}:{secret}".encode()
    return f"Basic {base64.b64encode(pair).decode()}"


def _token(
    application: PartnerApplication, ip: str = "203.0.113.7", secret: str = SECRET
) -> "Response":
    return Client().post(
        TOKEN_URL,
        {"grant_type": "client_credentials", "scope": "ratings:read"},
        headers={
            "Authorization": _basic(application, secret),
            "do-connecting-ip": ip,
        },
    )


def _revoke(application: PartnerApplication, ip: str = "203.0.113.7") -> "Response":
    return Client().post(
        REVOKE_URL,
        {"token": "made-up-unknown-token"},
        headers={"Authorization": _basic(application), "do-connecting-ip": ip},
    )


def _assert_throttled(response: "Response", *, at_least: int = 1) -> None:
    assert response.status_code == 429
    assert response.json() == THROTTLED
    assert response["Cache-Control"] == "no-store"
    retry_after = response["Retry-After"]
    assert retry_after.isdigit()
    assert int(retry_after) >= at_least


@override_settings(OAUTH_TOKEN_THROTTLE_PER_MINUTE=2)
def test_past_the_minute_limit_a_request_is_refused(
    application: PartnerApplication,
) -> None:
    assert _token(application).status_code == 200
    assert _token(application).status_code == 200

    response = _token(application)

    _assert_throttled(response)
    assert int(response["Retry-After"]) == 30
    assert AccessToken.objects.count() == 2
    assert SECRET not in response.content.decode()


@override_settings(OAUTH_TOKEN_THROTTLE_PER_MINUTE=1000, OAUTH_TOKEN_THROTTLE_PER_DAY=2)
def test_past_the_day_limit_a_request_waits_for_the_day(
    application: PartnerApplication,
) -> None:
    _token(application)
    _token(application)

    response = _token(application)

    _assert_throttled(response, at_least=60)
    assert int(response["Retry-After"]) == DAY - (8 * 3_600 + 30)


@override_settings(OAUTH_TOKEN_THROTTLE_PER_MINUTE=2)
def test_refused_requests_count_too(application: PartnerApplication) -> None:
    wrong = "made-up-wrong-secret-value"
    assert _token(application, secret=wrong).status_code == 401
    malformed = Client().post(
        TOKEN_URL,
        "not a form",
        content_type="text/plain",
        headers={"do-connecting-ip": "203.0.113.7"},
    )
    assert malformed.status_code == 400

    _assert_throttled(_token(application))


@override_settings(OAUTH_TOKEN_THROTTLE_PER_MINUTE=2)
def test_the_token_and_revoke_endpoints_share_one_budget(
    application: PartnerApplication,
) -> None:
    assert _token(application).status_code == 200
    assert _revoke(application).status_code == 200

    _assert_throttled(_revoke(application))
    _assert_throttled(_token(application))


@override_settings(OAUTH_TOKEN_THROTTLE_PER_MINUTE=1)
def test_each_client_ip_has_its_own_budget(application: PartnerApplication) -> None:
    assert _token(application, ip="203.0.113.7").status_code == 200
    _assert_throttled(_token(application, ip="203.0.113.7"))

    assert _token(application, ip="198.51.100.20").status_code == 200


@override_settings(OAUTH_TOKEN_THROTTLE_PER_MINUTE=1)
def test_a_forwarded_for_header_does_not_change_the_bucket(
    application: PartnerApplication,
) -> None:
    assert _token(application).status_code == 200

    response = Client().post(
        TOKEN_URL,
        {"grant_type": "client_credentials", "scope": "ratings:read"},
        headers={
            "Authorization": _basic(application),
            "do-connecting-ip": "203.0.113.7",
            "X-Forwarded-For": "198.51.100.99",
        },
    )

    _assert_throttled(response)


def test_the_limits_are_read_on_each_request(application: PartnerApplication) -> None:
    with override_settings(OAUTH_TOKEN_THROTTLE_PER_MINUTE=1):
        assert _token(application).status_code == 200
        _assert_throttled(_token(application))

    with override_settings(OAUTH_TOKEN_THROTTLE_PER_MINUTE=10):
        assert _token(application).status_code == 200


@override_settings(OAUTH_TOKEN_THROTTLE_PER_MINUTE=1)
def test_a_throttled_request_needs_no_csrf_token(
    application: PartnerApplication,
) -> None:
    client = Client(enforce_csrf_checks=True)
    headers = {"Authorization": _basic(application), "do-connecting-ip": "203.0.113.7"}
    data = {"grant_type": "client_credentials", "scope": "ratings:read"}

    assert client.post(TOKEN_URL, data, headers=headers).status_code == 200
    _assert_throttled(client.post(TOKEN_URL, data, headers=headers))
