"""The rating card's own per client IP limit (issue #96, ADR 0140)."""

from typing import Any

import pytest
from django.test import Client

from apps.embed.tests.cards import ORIGIN, card_url, path_of, shown_player

pytestmark = pytest.mark.django_db

IP = {"do-connecting-ip": "203.0.113.7"}
OTHER_IP = {"do-connecting-ip": "203.0.113.8"}


def test_over_the_limit_the_neutral_card_comes_with_a_429(settings: Any) -> None:
    settings.EMBED_CARD_THROTTLE_PER_MINUTE = 2
    url = card_url(shown_player().public_code)
    client = Client()
    neutral = client.get(path_of("zzz"), headers=IP).content
    assert b"3.51" in client.get(url, headers=IP).content

    refused = client.get(url, headers=IP)

    assert refused.status_code == 429
    assert refused.content == neutral
    assert refused["Cache-Control"] == "no-store"
    # The throttle's clock stands at the middle of a minute in tests.
    assert refused["Retry-After"] == "30"
    # The app's sites can still frame it, so they show the neutral card.
    assert "X-Frame-Options" not in refused
    assert f"frame-ancestors {ORIGIN}" in refused["Content-Security-Policy"]
    assert refused["Vary"] == "Sec-Fetch-Dest"
    assert b"3.51" in client.get(url, headers=OTHER_IP).content


def test_the_day_limit_holds_too(settings: Any) -> None:
    settings.EMBED_CARD_THROTTLE_PER_DAY = 1
    client = Client()

    assert client.get(card_url("zzz"), headers=IP).status_code == 200
    assert client.get(card_url("zzz"), headers=IP).status_code == 429


def test_the_card_spends_no_other_budget(settings: Any) -> None:
    settings.API_CLIENT_IP_THROTTLE_PER_MINUTE = 1
    client = Client()

    for _ in range(3):
        assert client.get(card_url("zzz"), headers=IP).status_code == 200
    assert client.get("/api/v1/status/ratings", headers=IP).status_code == 200


def test_both_versions_spend_one_budget(settings: Any) -> None:
    settings.EMBED_CARD_THROTTLE_PER_MINUTE = 1
    client = Client()

    assert client.get("/embed/v1/players/zzz/card", headers=IP).status_code == 200
    refused = client.get(path_of("zzz"), headers=IP)
    assert refused.status_code == 429
    assert "frame-ancestors 'none'" in refused["Content-Security-Policy"]
    old = client.get("/embed/v1/players/zzz/card", headers=IP)
    assert old.status_code == 429
    assert "frame-ancestors *" in old["Content-Security-Policy"]


def test_a_refused_method_is_not_counted(settings: Any) -> None:
    settings.EMBED_CARD_THROTTLE_PER_MINUTE = 1
    client = Client()

    assert client.post(card_url("zzz"), headers=IP).status_code == 405
    assert client.get(card_url("zzz"), headers=IP).status_code == 200
