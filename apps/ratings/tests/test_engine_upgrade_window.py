"""Between the deploy of an engine release and its recompute (issue #418).

An engine release changes the config version, so until a full replay the
stored ratings and the engine snapshot are the old release's (ADR 0161,
``docs/engine.md``). These tests label what the installed engine stored
the way engine 1.0.0 left it, then check that no live update builds on
it, and that the replay a match asks for, or the recompute, moves every
rating to the installed engine. Made-up data only.
"""

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from io import StringIO

import pytest
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, override_settings
from open_engine import RatingEngine, SnapshotError

from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, MatchType, Team
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.engine_adapter import engine_version, live_config, load_config
from apps.ratings.models import (
    EngineSnapshot,
    RatingHistory,
    RatingReplay,
    RatingReplayRequest,
    RatingState,
)
from apps.ratings.services import (
    LiveUpdateOutcome,
    ReplayOutcome,
    recompute_ratings,
    replay_ratings,
    update_ratings_for_match,
)
from apps.ratings.tests.builders import PLAYED_ON, saved_match

pytestmark = pytest.mark.django_db

OLD_VERSION = "1.0.0"
# What a self-reported-only player could show on the old release.
OLD_RELIABILITY = 68.3
AS_OF = PLAYED_ON + timedelta(days=10)

Pair = tuple[Player, Player]


def _pair() -> Pair:
    return PlayerFactory.create(), PlayerFactory.create()


def _tournament_match(pair: Pair, day: int) -> Match:
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [pair[0]], Team.B: [pair[1]]},
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
        played_on=PLAYED_ON + timedelta(days=day),
    )
    return match


def _self_reported_match(pair: Pair, day: int) -> Match:
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [pair[0]], Team.B: [pair[1]]},
        confirm=((Team.A, 0), (Team.B, 0)),
        played_on=PLAYED_ON + timedelta(days=day),
    )
    assert match.match_type == MatchType.SELF_REPORTED
    return match


def _rate(match: Match) -> None:
    assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.UPDATED


def _label_as_the_old_release_left_it() -> None:
    """Give the stored ratings and the snapshot engine 1.0.0's labels.

    The parameter fingerprint stays: the release changed no parameter.
    """
    fingerprint = replace(load_config(), version=OLD_VERSION).fingerprint()
    assert fingerprint != live_config().config_fingerprint
    row = EngineSnapshot.objects.get()
    assert row.parameter_fingerprint == live_config().parameter_fingerprint
    row.engine_version = OLD_VERSION
    row.config_version = OLD_VERSION
    row.config_fingerprint = fingerprint
    row.snapshot = {
        **row.snapshot,
        "engine_version": OLD_VERSION,
        "config_version": OLD_VERSION,
        "config_fingerprint": fingerprint,
    }
    row.save()
    for state in RatingState.objects.all():
        state.engine_version = OLD_VERSION
        state.config_version = OLD_VERSION
        state.save()


def _stored() -> dict[int, tuple[float, float, str, str]]:
    return {
        state.pk: (
            state.rating,
            state.reliability,
            state.engine_version,
            state.config_version,
        )
        for state in RatingState.objects.all()
    }


def _versions() -> set[tuple[str, str]]:
    return {
        (state.engine_version, state.config_version)
        for state in RatingState.objects.all()
    }


def _run(*args: str) -> str:
    out = StringIO()
    call_command("recompute_ratings", "--as-of", AS_OF.isoformat(), *args, stdout=out)
    return out.getvalue()


def test_the_engine_refuses_the_old_snapshot() -> None:
    """Why a live update must not continue it: the engine cannot load it."""
    _rate(_tournament_match(_pair(), 0))
    config = load_config()
    RatingEngine.from_snapshot(EngineSnapshot.objects.get().snapshot, config)

    _label_as_the_old_release_left_it()

    with pytest.raises(SnapshotError):
        RatingEngine.from_snapshot(EngineSnapshot.objects.get().snapshot, config)


def test_a_match_confirmed_first_moves_every_rating_through_its_replay() -> None:
    playing, others = _pair(), _pair()
    _rate(_tournament_match(playing, 0))
    _rate(_tournament_match(others, 1))
    _label_as_the_old_release_left_it()
    stored = _stored()
    history = RatingHistory.objects.count()
    match = _tournament_match(playing, 2)

    outcome = update_ratings_for_match(match.pk)

    assert outcome == LiveUpdateOutcome.REPLAY_NEEDED
    assert _stored() == stored
    assert RatingHistory.objects.count() == history
    assert RatingReplayRequest.objects.get().earliest_date == match.played_on

    assert replay_ratings(as_of=AS_OF) == ReplayOutcome.REPLAYED

    # The players who are not in the match move too.
    assert set(_stored()) == set(stored)
    current = (engine_version(), live_config().config_version)
    assert _versions() == {current}
    row = EngineSnapshot.objects.get()
    assert (row.engine_version, row.config_version) == current
    assert row.config_fingerprint == live_config().config_fingerprint
    assert RatingState.objects.get(player=playing[0]).matches_played == 2
    _rate(_tournament_match(playing, 11))


def test_the_recompute_brings_every_rating_to_the_installed_engine() -> None:
    self_reported, others = _pair(), _pair()
    _rate(_self_reported_match(self_reported, 0))
    _rate(_tournament_match(others, 1))
    _label_as_the_old_release_left_it()
    state = RatingState.objects.get(player=self_reported[0])
    state.reliability = OLD_RELIABILITY
    state.save()
    stored = _stored()

    dry_run = _run("--dry-run")

    assert f"Ratings changed: {len(stored)}" in dry_run
    assert "Ratings created: 0" in dry_run
    assert "Ratings removed: 0" in dry_run
    assert _stored() == stored
    assert not RatingReplay.objects.exists()

    written = _run()

    assert f"Ratings changed: {len(stored)}" in written
    assert _versions() == {(engine_version(), live_config().config_version)}
    state.refresh_from_db()
    assert state.reliability < load_config().established_reliability_threshold

    again = _run()

    assert "Ratings changed: 0" in again
    assert f"Ratings unchanged: {len(stored)}" in again


def test_a_path_keeps_its_ratings_engine_version_until_the_recompute() -> None:
    me, rival = _pair()
    _rate(_tournament_match((me, rival), 0))
    _label_as_the_old_release_left_it()
    stored = RatingState.objects.get(player=me).reliability_path
    assert stored is not None
    client = Client()
    client.force_login(me.account)

    def served() -> dict[str, object]:
        body = client.get(f"/api/v1/players/{me.public_code}/ratings").json()
        path: dict[str, object] = body["ratings"]["singles"]["reliability_path"]
        return path

    assert served() == {**stored, "engine_version": OLD_VERSION}

    cache.clear()
    recompute_ratings(as_of=AS_OF)

    assert served()["engine_version"] == engine_version()
    cache.clear()


@pytest.fixture
def _predictions() -> Iterator[None]:
    # The throttles' counters live in the cache.
    cache.clear()
    with override_settings(MATCH_PREDICTIONS_ENABLED=True):
        yield
    cache.clear()


@pytest.mark.usefixtures("_predictions")
def test_predictions_answer_again_after_the_recompute() -> None:
    me, rival = _pair()
    _rate(_tournament_match((me, rival), 0))
    _label_as_the_old_release_left_it()
    client = Client()
    client.force_login(me.account)

    def status() -> int:
        response = client.get(
            "/api/v1/me/match-prediction",
            {
                "format": "singles",
                "team": [me.public_code],
                "opponents": [rival.public_code],
            },
        )
        return int(response.status_code)

    assert status() == 503

    recompute_ratings(as_of=AS_OF)

    assert status() == 200


@pytest.fixture
def _simulations() -> Iterator[None]:
    # The throttles' counters live in the cache.
    cache.clear()
    with override_settings(RATING_SIMULATIONS_ENABLED=True):
        yield
    cache.clear()


@pytest.mark.usefixtures("_simulations")
def test_simulations_answer_again_after_the_recompute() -> None:
    """The recompute moves the ratings and the engine's saved state at once
    (ADR 0160)."""
    me, rival = _pair()
    _rate(_tournament_match((me, rival), 0))
    _label_as_the_old_release_left_it()
    client = Client()
    client.force_login(me.account)

    def ask() -> tuple[int, str | None]:
        response = client.get(
            "/api/v1/me/rating-simulation",
            {
                "format": "singles",
                "team": [me.public_code],
                "opponents": [rival.public_code],
                "match_type": "league",
                "games": ["11-7"],
            },
        )
        return response.status_code, response.json().get("outcome")

    assert ask() == (503, None)

    recompute_ratings(as_of=AS_OF)

    assert ask() == (200, "estimated")
