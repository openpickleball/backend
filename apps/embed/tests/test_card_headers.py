"""The rating card's headers, and no exception anywhere else (issue #96, ADR
0140).

``config/tests/test_security_headers.py`` checks the same under production
settings, in both CSP modes.
"""

import pytest
from django.test import Client, override_settings

from apps.embed.tests.cards import card_url, shown_player

pytestmark = pytest.mark.django_db

ORIGIN = "https://club.example.org"
POLICY = {
    "default-src 'none'",
    "style-src 'self'",
    "img-src 'self'",
    "font-src 'self'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors *",
}


def _policy(value: str) -> set[str]:
    return {part.strip() for part in value.split(";") if part.strip()}


def test_any_site_may_frame_the_card_and_nothing_else_is_loosened() -> None:
    for code in (shown_player().public_code, "zzz"):
        response = Client().get(card_url(code))

        assert _policy(response["Content-Security-Policy"]) == POLICY
        assert "Content-Security-Policy-Report-Only" not in response
        assert "X-Frame-Options" not in response
        assert response["Referrer-Policy"] == "no-referrer"
        assert response["X-Content-Type-Options"] == "nosniff"
        assert response["X-Robots-Tag"] == "noindex"
        assert response["Cache-Control"] == "private, max-age=300"
        assert "camera=()" in response["Permissions-Policy"]


@pytest.mark.parametrize(
    "path",
    [
        "/embed/",
        "/embed/v1/",
        "/embed/v1/card.js",
        "/embed/v1/players/zzz",
        "/embed/v1/players/zzz/card/",
        "/embed/v1/players/z/z/card",
        "/embed/v2/players/zzz/card",
        "/api/v1/health/live",
        "/api/v1/players/zzz/ratings",
        "/.well-known/security.txt",
        "/oauth/authorize/",
        "/_allauth/openapi.html",
    ],
)
def test_every_other_route_refuses_framing(path: str) -> None:
    response = Client().get(path)

    assert response["X-Frame-Options"] == "DENY"
    sent = [
        response[name]
        for name in (
            "Content-Security-Policy",
            "Content-Security-Policy-Report-Only",
        )
        if name in response
    ]
    assert sent
    for value in sent:
        assert "frame-ancestors 'none'" in _policy(value)


def test_a_refused_method_refuses_framing() -> None:
    assert Client().post(card_url("zzz"))["X-Frame-Options"] == "DENY"


def test_the_card_has_no_cors_header() -> None:
    with override_settings(CORS_ALLOWED_ORIGINS=[ORIGIN]):
        response = Client().get(card_url("zzz"), HTTP_ORIGIN=ORIGIN)
        api = Client().get("/api/v1/health/live", HTTP_ORIGIN=ORIGIN)

    assert not [name for name in response.headers if name.startswith("Access-Control")]
    assert api["Access-Control-Allow-Origin"] == ORIGIN
    other = Client().get("/api/v1/health/live", HTTP_ORIGIN=ORIGIN)
    assert "Access-Control-Allow-Origin" not in other
