"""``club_visibility`` replaces ``home_club_visibility`` (#884, ADR 0173).

There is one stored value with two names in the API, so the two never
disagree. An app that reads and saves only the old name keeps working, and
so does one that uses only the new name. Made-up data only.
"""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.audit.models import AuditAction, AuditEvent
from apps.players.models import Player, PlayerPrivacy
from apps.players.services import CLUBS_FROM_18_MESSAGE
from apps.players.tests.factories import PlayerFactory
from config.api import api

pytestmark = pytest.mark.django_db

ME_PLAYER = "/api/v1/me/player"
NEW, OLD = "club_visibility", "home_club_visibility"
DISAGREE = "Send club_visibility only, or the same value in both."


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _save(player: Player, privacy: dict[str, Any]) -> Any:
    client = Client()
    client.force_login(player.account)
    return client.patch(
        ME_PLAYER, json.dumps({"privacy": privacy}), content_type="application/json"
    )


def _names(response: Any) -> tuple[str, str]:
    privacy = response.json()["privacy"]
    return privacy[NEW], privacy[OLD]


def _stored(player: Player) -> str:
    return PlayerPrivacy.objects.get(player=player).club_visibility


def _errors(response: Any) -> list[tuple[str, str]]:
    assert response.status_code == 422
    return [(error["field"], error["message"]) for error in response.json()["errors"]]


@pytest.mark.parametrize("sent", [[NEW], [OLD], [NEW, OLD]])
def test_either_name_saves_the_one_value(sent: list[str]) -> None:
    player = PlayerFactory.create()

    hidden = _save(player, dict.fromkeys(sent, "private"))

    assert hidden.status_code == 200, hidden.content
    assert _names(hidden) == ("private", "private")
    assert _stored(player) == "private"
    assert _names(_save(player, dict.fromkeys(sent, "signed_in"))) == (
        "signed_in",
        "signed_in",
    )


def test_the_event_has_the_new_name_whichever_was_sent() -> None:
    player = PlayerFactory.create()

    _save(player, {OLD: "private"})

    [event] = AuditEvent.objects.filter(action=AuditAction.PRIVACY_CHANGE)
    assert event.before == {NEW: "signed_in"}
    assert event.after == {NEW: "private"}


@pytest.mark.parametrize(
    ("new", "old"),
    [("private", "signed_in"), ("signed_in", "private"), (None, "private")],
)
def test_two_values_that_differ_are_refused(new: str | None, old: str) -> None:
    player = PlayerFactory.create()

    response = _save(player, {NEW: new, OLD: old, "stats_visibility": "private"})

    assert _errors(response) == [(f"body.privacy.{OLD}", DISAGREE)]
    stored = PlayerPrivacy.objects.get(player=player)
    assert (stored.club_visibility, stored.stats_visibility) == (
        "signed_in",
        "signed_in",
    )


@pytest.mark.parametrize(
    ("sent", "reported"), [([NEW], NEW), ([OLD], OLD), ([NEW, OLD], NEW)]
)
def test_a_minor_is_refused_at_the_name_they_sent(
    sent: list[str], reported: str
) -> None:
    minor = PlayerFactory.create(minor=True)

    response = _save(minor, dict.fromkeys(sent, "signed_in"))

    assert _errors(response) == [(f"body.privacy.{reported}", CLUBS_FROM_18_MESSAGE)]
    assert _stored(minor) == "private"
    # The stored value is always accepted.
    assert _save(minor, dict.fromkeys(sent, "private")).status_code == 200


def test_null_is_refused_as_for_any_setting() -> None:
    player = PlayerFactory.create()
    [(_, message)] = _errors(_save(player, {"stats_visibility": None}))

    for name in (NEW, OLD):
        assert _errors(_save(player, {name: None})) == [
            (f"body.privacy.{name}", message)
        ]


def test_another_settings_refusal_keeps_its_own_name() -> None:
    minor = PlayerFactory.create(minor=True)

    response = _save(minor, {OLD: "private", "search_visibility": "signed_in"})

    assert [field for field, _ in _errors(response)] == [
        "body.privacy.search_visibility"
    ]


def test_only_the_old_name_is_deprecated() -> None:
    schemas = api.get_openapi_schema()["components"]["schemas"]

    for name in ("PrivacyIn", "PrivacyOut"):
        properties = schemas[name]["properties"]
        assert properties[OLD].get("deprecated") is True
        assert "deprecated" not in properties[NEW]
