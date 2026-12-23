"""The rating card's headers, and no exception anywhere else (issue #96, ADR
0140, ADR 0149).

``config/tests/test_security_headers.py`` checks the same under production
settings, in both CSP modes.
"""

import pytest
from django.test import Client, override_settings

from apps.embed.tests.cards import (
    ORIGIN,
    card_app,
    card_url,
    link,
    path_of,
    shown_player,
)
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import linking_application

pytestmark = pytest.mark.django_db

V1 = "/embed/v1/players/zzz/card"
OTHER_ORIGIN = "https://shop.example.org:8443"
POLICY = {
    "default-src 'none'",
    "style-src 'self'",
    "img-src 'self'",
    "font-src 'self'",
    "base-uri 'none'",
    "form-action 'none'",
}


def _policy(value: str) -> set[str]:
    return {part.strip() for part in value.split(";") if part.strip()}


def _framed_by(url: str) -> str:
    [ancestors] = [
        part.removeprefix("frame-ancestors ")
        for part in _policy(Client().get(url)["Content-Security-Policy"])
        if part.startswith("frame-ancestors")
    ]
    return ancestors


def test_only_the_framing_differs_from_card_to_card() -> None:
    for url, ancestors in (
        (V1, "*"),
        (card_url(shown_player().public_code), ORIGIN),
        (card_url("zzz"), ORIGIN),
        (path_of("zzz"), "'none'"),
    ):
        response = Client().get(url)

        assert _policy(response["Content-Security-Policy"]) == {
            *POLICY,
            f"frame-ancestors {ancestors}",
        }
        assert "Content-Security-Policy-Report-Only" not in response
        assert "X-Frame-Options" not in response
        assert response["Referrer-Policy"] == "no-referrer"
        assert response["X-Content-Type-Options"] == "nosniff"
        assert response["X-Robots-Tag"] == "noindex"
        assert response["Cache-Control"] == "private, max-age=300"
        assert "camera=()" in response["Permissions-Policy"]


def test_an_apps_card_is_framed_only_on_its_own_sites() -> None:
    """The heart of ADR 0149: one app's address does not work on another
    app's site."""
    app_b = linking_application(card_origins=OTHER_ORIGIN)
    player = link(shown_player(), app_b)
    url_a = card_url(player.public_code)
    url_b = card_url(player.public_code, app_b)

    assert _framed_by(url_a) == ORIGIN
    assert _framed_by(url_b) == OTHER_ORIGIN
    # Loading one never changes the next.
    assert _framed_by(url_a) == ORIGIN
    assert _framed_by(path_of("zzz")) == "'none'"
    assert _framed_by(V1) == "*"


def test_the_next_card_follows_a_changed_list() -> None:
    url = card_url(shown_player().public_code)

    def frames(origins: str) -> str:
        PartnerApplication.objects.filter(pk=card_app().pk).update(card_origins=origins)
        return _framed_by(url)

    assert frames(f"{ORIGIN} {OTHER_ORIGIN}") == f"{ORIGIN} {OTHER_ORIGIN}"
    assert frames("") == "'none'"
    # Written past the validator: checked again on the way out.
    assert frames(f"* https: {ORIGIN}; script-src * {ORIGIN}") == ORIGIN
    assert frames("*") == "'none'"


def test_a_v2_card_varies_on_where_it_is_shown() -> None:
    for url in (
        card_url(shown_player().public_code),
        card_url("zzz"),
        path_of("zzz"),
    ):
        assert Client().get(url)["Vary"] == "Sec-Fetch-Dest"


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
        "/embed/v2/",
        "/embed/v2/cards/",
        "/embed/v2/cards/zzz/",
        "/embed/v2/cards/zzz/card",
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
        response = Client().get(
            card_url(shown_player().public_code), HTTP_ORIGIN=ORIGIN
        )
        api = Client().get("/api/v1/health/live", HTTP_ORIGIN=ORIGIN)

    assert not [name for name in response.headers if name.startswith("Access-Control")]
    assert api["Access-Control-Allow-Origin"] == ORIGIN
    other = Client().get("/api/v1/health/live", HTTP_ORIGIN=ORIGIN)
    assert "Access-Control-Allow-Origin" not in other
