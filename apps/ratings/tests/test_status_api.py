"""The public rating status, GET /api/v1/status/ratings (#140, ADR 0069).

It needs no sign-in, is throttled per client IP only, is never cached,
and holds times, an age, and versions only. ``delayed`` means the oldest
confirmed match or ledger change not yet in ratings has waited longer
than ``OPEN_RATING_DELAY_THRESHOLD_SECONDS``. Made-up data only.
"""

import importlib.metadata
import json
import re
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db.models import QuerySet
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    FlagReason,
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    Team,
)
from apps.matches.tests.factories import raw_update
from apps.ratings.engine_adapter import engine_version, live_config
from apps.ratings.freshness import rating_freshness
from apps.ratings.models import (
    EngineSnapshot,
    LiveUpdateRefusal,
    RatingReplayRequest,
    ReplayReason,
)
from apps.ratings.services import (
    LiveUpdateOutcome,
    ReplayOutcome,
    replay_ratings,
    request_replay,
    update_ratings_for_match,
)
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

URL = "/api/v1/status/ratings"
THRESHOLD = 600
KEYS = {
    "status",
    "last_rating_update_at",
    "oldest_pending_age_seconds",
    "spec_version",
    "engine_version",
    "last_replay_as_of",
    "last_replay_config_version",
}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    with override_settings(OPEN_RATING_DELAY_THRESHOLD_SECONDS=THRESHOLD):
        yield
    cache.clear()


def _get(**headers: str) -> Any:
    return Client().get(URL, headers=headers)


def _body() -> dict[str, Any]:
    response = _get()
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


def _ago(seconds: int) -> datetime:
    return timezone.now() - timedelta(seconds=seconds)


def _snapshot_written_at(moment: datetime) -> None:
    # Test setup only: the snapshot's guard refuses a bulk change.
    QuerySet(model=EngineSnapshot).filter(
        parameter_fingerprint=live_config().parameter_fingerprint
    ).update(updated_at=moment)


def _match(**kwargs: Any) -> Match:
    # A tournament match, so the engine counts it.
    event = EventFactory.create(kind=EventKind.TOURNAMENT)
    match, _ = saved_match(event=event, **kwargs)
    return match


def _rated_match() -> Match:
    match = _match()
    assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.UPDATED
    return match


# No data yet


def test_no_data_yet_is_ok_with_nulls(settings: Any) -> None:
    assert _body() == {
        "status": "ok",
        "last_rating_update_at": None,
        "oldest_pending_age_seconds": None,
        "spec_version": settings.OPEN_RATING_SPEC_VERSION,
        "engine_version": engine_version(),
        "last_replay_as_of": None,
        "last_replay_config_version": None,
    }


def test_a_pending_or_voided_match_is_not_waiting_on_ratings() -> None:
    old = _ago(THRESHOLD * 10)
    for status in (MatchStatus.PENDING, MatchStatus.VOIDED):
        match = _match(status=status)
        raw_update(match, created_at=old)

    body = _body()

    assert body["status"] == "ok"
    assert body["oldest_pending_age_seconds"] is None


def test_a_match_held_as_a_possible_duplicate_is_not_waiting() -> None:
    match = _match()
    other = _match()
    MatchFlag.objects.create(
        match=match, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=other
    )
    for held in (match, other):
        raw_update(held, created_at=_ago(THRESHOLD * 10))

    body = _body()

    assert body["status"] == "ok"
    assert body["oldest_pending_age_seconds"] is None


# ok


def test_a_rated_match_is_ok_and_dates_the_last_update() -> None:
    _rated_match()
    row = EngineSnapshot.objects.get(
        parameter_fingerprint=live_config().parameter_fingerprint
    )

    body = _body()

    assert body["status"] == "ok"
    assert body["oldest_pending_age_seconds"] is None
    # The JSON time is to the millisecond.
    sent = datetime.fromisoformat(body["last_rating_update_at"])
    assert sent == row.updated_at.replace(
        microsecond=row.updated_at.microsecond // 1000 * 1000
    )


def test_a_quiet_period_after_the_last_update_is_ok() -> None:
    match = _rated_match()
    raw_update(match, created_at=_ago(THRESHOLD * 20))
    _snapshot_written_at(_ago(THRESHOLD * 10))

    body = _body()

    assert body["status"] == "ok"
    assert body["oldest_pending_age_seconds"] is None


def test_a_match_waiting_less_than_the_threshold_is_ok() -> None:
    _rated_match()
    _snapshot_written_at(_ago(THRESHOLD * 2))
    match = _match()
    raw_update(match, created_at=_ago(THRESHOLD - 60))

    body = _body()

    assert body["status"] == "ok"
    assert THRESHOLD - 61 <= body["oldest_pending_age_seconds"] <= THRESHOLD


# delayed


def test_a_confirmed_match_left_unrated_past_the_threshold_is_delayed() -> None:
    _rated_match()
    _snapshot_written_at(_ago(THRESHOLD * 2))
    match = _match()
    raw_update(match, created_at=_ago(THRESHOLD + 60))

    body = _body()

    assert body["status"] == "delayed"
    assert THRESHOLD + 59 <= body["oldest_pending_age_seconds"] <= THRESHOLD + 120


def test_the_first_confirmed_match_left_unrated_is_delayed() -> None:
    match = _match()
    raw_update(match, created_at=_ago(THRESHOLD + 60))

    assert _body()["status"] == "delayed"


def test_the_match_is_ok_again_once_rated() -> None:
    match = _match()
    raw_update(match, created_at=_ago(THRESHOLD + 60))
    assert _body()["status"] == "delayed"

    assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.UPDATED

    assert _body()["status"] == "ok"


def test_a_replay_request_left_past_the_threshold_is_delayed() -> None:
    request = request_replay(date(2026, 3, 1), ReplayReason.VOID)
    RatingReplayRequest.objects.filter(pk=request.pk).update(
        created_at=_ago(THRESHOLD + 60)
    )

    body = _body()

    assert body["status"] == "delayed"
    assert body["oldest_pending_age_seconds"] >= THRESHOLD + 59


def test_the_oldest_of_a_request_and_a_match_sets_the_age() -> None:
    _rated_match()
    _snapshot_written_at(_ago(THRESHOLD * 5))
    match = _match()
    raw_update(match, created_at=_ago(THRESHOLD * 2))
    request = request_replay(date(2026, 3, 1), ReplayReason.EDIT)
    RatingReplayRequest.objects.filter(pk=request.pk).update(
        created_at=_ago(THRESHOLD * 3)
    )

    age = _body()["oldest_pending_age_seconds"]

    assert THRESHOLD * 3 - 1 <= age <= THRESHOLD * 3 + 60


def test_a_changed_threshold_applies_on_the_next_request() -> None:
    match = _match()
    raw_update(match, created_at=_ago(THRESHOLD + 60))
    assert _body()["status"] == "delayed"

    with override_settings(OPEN_RATING_DELAY_THRESHOLD_SECONDS=THRESHOLD * 2):
        assert _body()["status"] == "ok"


def test_an_age_exactly_at_the_threshold_is_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    now = timezone.now()
    monkeypatch.setattr("apps.ratings.freshness.timezone.now", lambda: now)
    match = _match()
    raw_update(match, created_at=now - timedelta(seconds=THRESHOLD))
    body = _body()
    assert body["status"] == "ok"
    assert body["oldest_pending_age_seconds"] == THRESHOLD

    raw_update(match, created_at=now - timedelta(seconds=THRESHOLD + 1))
    assert _body()["status"] == "delayed"


def _refused_match(created_at: datetime) -> Match:
    # Self-reported and confirmed by one team only (ADR 0024): the engine
    # refuses it in a live update.
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        divisions={Team.A: ("mens",), Team.B: ("mens",)},
        confirm=[(Team.A, 0)],
    )
    raw_update(match, created_at=created_at)
    assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.REJECTED
    return match


def test_a_match_the_engine_refused_is_not_pending() -> None:
    # The engine refused it, so it waits for the next replay by design,
    # not on a stopped pipeline (#424).
    raw_update(_rated_match(), created_at=_ago(THRESHOLD * 20))
    _snapshot_written_at(_ago(THRESHOLD * 2))
    _refused_match(_ago(THRESHOLD + 60))

    body = _body()

    assert body["status"] == "ok"
    assert body["oldest_pending_age_seconds"] is None


def test_a_match_the_engine_has_not_tried_still_delays_next_to_a_refused_one() -> None:
    _rated_match()
    _snapshot_written_at(_ago(THRESHOLD * 5))
    _refused_match(_ago(THRESHOLD * 3))
    untried = _match()
    raw_update(untried, created_at=_ago(THRESHOLD + 60))

    body = _body()

    assert body["status"] == "delayed"
    assert THRESHOLD + 59 <= body["oldest_pending_age_seconds"] <= THRESHOLD + 120


def test_a_refusal_on_another_config_does_not_hide_a_match() -> None:
    # With no snapshot row for the loaded config (an engine upgrade before
    # the recompute), every counted Match is pending, refused or not.
    match = _refused_match(_ago(THRESHOLD + 60))
    other = EngineSnapshot.objects.create(
        parameter_fingerprint="another-fingerprint",
        config_fingerprint="another-config",
        config_version="another",
        engine_version="0.0.0",
    )
    LiveUpdateRefusal.objects.filter(match=match).update(snapshot=other)
    QuerySet(model=EngineSnapshot).filter(
        parameter_fingerprint=live_config().parameter_fingerprint
    ).delete()

    assert _body()["status"] == "delayed"


# Replay provenance


def test_the_last_replay_gives_its_as_of_and_config_version() -> None:
    _rated_match()
    request_replay(date(2026, 3, 1), ReplayReason.EDIT)
    assert replay_ratings() == ReplayOutcome.REPLAYED

    body = _body()

    assert body["status"] == "ok"
    assert body["oldest_pending_age_seconds"] is None
    assert body["last_replay_as_of"] == timezone.now().date().isoformat()
    assert body["last_replay_config_version"] == live_config().config_version


# Engine version


def test_it_reports_the_installed_engine_version() -> None:
    sent = _body()["engine_version"]

    assert sent == engine_version()
    assert sent == importlib.metadata.version("openpickleball-engine")


# What the response holds


def test_the_response_holds_only_times_an_age_and_versions() -> None:
    match = _rated_match()
    match_codes = {str(match.public_code)}
    match_codes |= {
        str(code)
        for code in Match.objects.values_list(
            "participants__player__public_code", flat=True
        )
    }

    response = _get()
    body = response.json()

    assert set(body) == KEYS
    for code in match_codes:
        assert code not in response.content.decode()
    # No OPEN Code of any kind (a type letter, a dash, then the code).
    assert not re.search(r"\b[A-Z]-[0-9A-Z]{4,}", response.content.decode())


def test_the_response_is_never_cached() -> None:
    response = _get()

    assert "no-store" in response["Cache-Control"]


def test_it_needs_no_sign_in() -> None:
    assert _get().status_code == 200


def test_it_reads_no_snapshot_json() -> None:
    from django.db import connection

    _rated_match()
    with CaptureQueriesContext(connection) as queries:
        rating_freshness()

    snapshot_reads = [
        query["sql"]
        for query in queries.captured_queries
        if "ratings_enginesnapshot" in query["sql"]
    ]
    assert snapshot_reads
    assert all('"snapshot"' not in sql for sql in snapshot_reads)


# Throttle


@override_settings(
    API_CLIENT_IP_THROTTLE_PER_MINUTE=2, API_CLIENT_IP_THROTTLE_PER_DAY=100
)
def test_it_is_throttled_per_client_ip() -> None:
    first = {"do-connecting-ip": "203.0.113.7"}
    statuses = [_get(**first).status_code for _ in range(3)]

    assert statuses == [200, 200, 429]
    assert _get(**first)["Retry-After"]
    assert _get(**{"do-connecting-ip": "203.0.113.8"}).status_code == 200


# The OpenAPI document


def test_the_document_names_the_operation() -> None:
    from config.api import api

    document = json.loads(json.dumps(api.get_openapi_schema()))
    operation = document["paths"]["/api/v1/status/ratings"]["get"]

    assert operation["operationId"] == "status_ratings"
    assert "security" not in operation
    assert "429" in operation["responses"]
