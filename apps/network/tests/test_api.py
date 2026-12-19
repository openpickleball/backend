"""The public network stats, GET /api/v1/status/network (#580, ADR 0143).

It needs no sign-in, is throttled per client IP only, reads one stored
row, and is publicly cached for five minutes on the 200 and the 304 only.
Made-up data only.
"""

import json
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import MatchStatus
from apps.matches.tests.factories import MatchFactory
from apps.network.models import COUNT_FIELDS, NetworkSnapshot
from apps.network.services import refresh_network_snapshot
from apps.partners.tests.factories import approved_application
from apps.ratings.tests.factories import make_replay, make_state

pytestmark = pytest.mark.django_db

URL = "/api/v1/status/network"
HIDDEN = {"count": None, "below_threshold": True}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _get(headers: dict[str, str] | None = None, client: Client | None = None) -> Any:
    return (client or Client()).get(URL, headers=headers)


def _stored(**values: Any) -> NetworkSnapshot:
    return NetworkSnapshot.objects.create(
        **{
            "pk": 1,
            "generated_at": datetime(2026, 6, 30, 12, 10, tzinfo=UTC),
            "matches_total": 1230,
            "matches_last_30_days": 40,
            "players_rated_singles": 10,
            "last_replay_as_of": date(2026, 6, 29),
            "last_replay_config_version": "1.0.0",
            "last_replay_config_fingerprint": "fedcba9876543210",
            **values,
        }
    )


# The answer


def test_it_shows_the_stored_stats_without_sign_in() -> None:
    _stored()

    response = _get()

    assert response.status_code == 200
    assert response.json() == {
        "generated_at": "2026-06-30T12:10:00Z",
        "demonstration": True,
        "matches_total": {"count": 1230, "below_threshold": False},
        "matches_last_30_days": {"count": 40, "below_threshold": False},
        "players_rated_singles": {"count": 10, "below_threshold": False},
        "players_rated_doubles": HIDDEN,
        "organizers_active_last_30_days": HIDDEN,
        "events_active_last_30_days": HIDDEN,
        "partner_applications_approved": HIDDEN,
        "last_replay_as_of": "2026-06-29",
        "last_replay_config_version": "1.0.0",
        "last_replay_config_fingerprint": "fedcba9876543210",
    }


def test_an_empty_network_hides_every_count_and_has_no_replay() -> None:
    refresh_network_snapshot()

    body = _get().json()

    assert [body[name] for name in COUNT_FIELDS] == [HIDDEN] * 7
    assert body["last_replay_as_of"] is None
    assert body["last_replay_config_version"] is None
    assert body["last_replay_config_fingerprint"] is None


def test_it_names_no_player_organizer_event_or_partner() -> None:
    organizer = verified_organizer(name="Made-up Ladder Club")
    event = EventFactory.create(organizer=organizer, name="Made-up Summer League")
    matches = [
        MatchFactory.create(
            status=MatchStatus.CONFIRMED,
            played_on=datetime.now(UTC).date(),
            event=event,
        )
        for _ in range(10)
    ]
    players = [row.player for match in matches for row in match.participants.all()]
    for player in players:
        make_state(player, rating_format="singles")
    application = approved_application(name="Made-up Partner App")
    make_replay()
    refresh_network_snapshot()

    response = _get()

    text = response.content.decode()
    assert response.json()["matches_total"]["count"] == 10
    assert response.json()["players_rated_singles"]["count"] == 20
    hidden = {organizer.name, event.name, application.name, application.client_id}
    hidden |= {organizer.public_code, event.public_code}
    hidden |= {match.public_code for match in matches}
    for player in players:
        hidden |= {player.public_code, player.display_name}
    for value in hidden:
        assert str(value) not in text
    # No OPEN Code of any kind (a type letter, a dash, then the code).
    assert not re.search(r"\b[A-Z]-[0-9A-Z]{4,}", text)


def test_it_reads_one_stored_row_and_counts_nothing() -> None:
    _stored()

    with CaptureQueriesContext(connection) as queries:
        assert _get().status_code == 200

    [query] = queries.captured_queries
    assert 'FROM "network_networksnapshot"' in query["sql"]
    assert "JOIN" not in query["sql"]
    assert "COUNT(" not in query["sql"]


def test_no_snapshot_yet_is_a_503_and_not_publicly_cached() -> None:
    response = _get()

    assert response.status_code == 503
    assert response.json() == {
        "code": "error",
        "message": "The network stats are not ready yet.",
        "errors": [],
    }
    assert "public" not in response.get("Cache-Control", "")
    assert "ETag" not in response


# Caching


def test_the_answer_is_publicly_cached_for_five_minutes_with_a_strong_etag() -> None:
    _stored()

    response = _get()

    assert response["Cache-Control"] == "public, max-age=300"
    assert re.fullmatch(r'"[0-9a-f]{64}"', response["ETag"])
    assert _get()["ETag"] == response["ETag"]


def test_a_matching_etag_gets_a_304_with_both_headers() -> None:
    _stored()
    etag = _get()["ETag"]

    for sent in (etag, f"W/{etag}", f'"other", {etag}', "*"):
        response = _get({"if-none-match": sent})

        assert response.status_code == 304
        assert response.content == b""
        assert response["ETag"] == etag
        assert response["Cache-Control"] == "public, max-age=300"


def test_a_new_snapshot_changes_the_etag() -> None:
    _stored()
    etag = _get()["ETag"]
    NetworkSnapshot.objects.update(matches_total=1240)

    response = _get({"if-none-match": etag})

    assert response.status_code == 200
    assert response["ETag"] != etag
    assert response.json()["matches_total"]["count"] == 1240


def test_an_answer_with_a_cookie_is_private() -> None:
    _stored()
    client = Client()
    client.force_login(UserFactory.create())
    # An ended session: the middleware expires its cookie on the answer.
    client.session.flush()

    unconditional: dict[str, str] = {}
    for headers in (unconditional, {"if-none-match": _get()["ETag"]}):
        client.cookies["sessionid"] = "made-up-unknown-session"
        response = _get(headers, client)
        assert response.cookies
        assert response["Cache-Control"] == "max-age=300, private"


# Throttle


@override_settings(
    API_CLIENT_IP_THROTTLE_PER_MINUTE=2, API_CLIENT_IP_THROTTLE_PER_DAY=100
)
def test_it_is_throttled_per_client_ip_and_a_429_is_not_publicly_cached() -> None:
    _stored()
    first = {"do-connecting-ip": "203.0.113.7"}

    assert [_get(first).status_code for _ in range(2)] == [200, 200]
    refused = _get(first)

    assert refused.status_code == 429
    assert refused["Retry-After"]
    assert "public" not in refused.get("Cache-Control", "")
    assert _get({"do-connecting-ip": "203.0.113.8"}).status_code == 200


# The OpenAPI document


def test_the_document_describes_the_operation_and_the_rule() -> None:
    from config.api import api

    document = json.loads(json.dumps(api.get_openapi_schema()))
    operation = document["paths"][URL]["get"]

    assert operation["operationId"] == "get_network_status"
    assert operation["tags"] == ["status"]
    assert "security" not in operation
    assert {"200", "304", "429", "503"} <= set(operation["responses"])
    count = document["components"]["schemas"]["NetworkCountOut"]["properties"]
    assert "rounded down to the nearest 10" in count["count"]["description"]
    assert "fewer than 10" in count["below_threshold"]["description"]
