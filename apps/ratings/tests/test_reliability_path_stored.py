"""The stored reliability path (issue #567, ADR 0163).

``apply_rating`` stores the engine's reliability path on the
``RatingState`` in the same save as the rating it explains. It is not a
rating value: it is not in the history or the Audit Event, and a path that
changes alone moves only the path. Made-up data only.
"""

import dataclasses
from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import open_engine
import pytest
from django.core.exceptions import ValidationError

from apps.audit.models import AuditEvent
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, MatchStatus, Team
from apps.matches.tests.factories import MatchFactory
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings import services
from apps.ratings.cache import player_scope
from apps.ratings.engine_adapter import (
    AssumedMatch,
    ReliabilityPath,
    load_config,
    reliability_path,
)
from apps.ratings.models import (
    EngineSnapshot,
    MatchUpdate,
    RatingChangeKind,
    RatingHistory,
    RatingReplay,
    RatingState,
)
from apps.ratings.services import (
    VALUE_FIELDS,
    LiveUpdateOutcome,
    RecomputeChangeKind,
    apply_rating,
    recompute_ratings,
    record_replay,
    update_ratings_for_match,
)
from apps.ratings.signals import rating_changed
from apps.ratings.tests.builders import PLAYED_ON, saved_match
from apps.ratings.tests.factories import (
    STORED_RELIABILITY_PATH,
    make_state,
    rating_summary,
    replay_provenance,
    state_values,
)
from apps.ratings.tests.factories import (
    reliability_path as made_up_path,
)

pytestmark = pytest.mark.django_db

AS_OF = PLAYED_ON + timedelta(days=30)


def _as_stored(path: ReliabilityPath) -> dict[str, Any]:
    stored = dataclasses.asdict(path)
    stored["assumed_match"]["played_on"] = path.assumed_match.played_on.isoformat()
    return stored


def _singles(pair: tuple[Player, Player], day: int) -> Match:
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [pair[0]], Team.B: [pair[1]]},
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
        played_on=PLAYED_ON + timedelta(days=day),
    )
    return match


def _pair() -> tuple[Player, Player]:
    return PlayerFactory.create(), PlayerFactory.create()


def _engine_paths() -> dict[int, dict[str, Any]]:
    """What the engine the stored snapshot holds says of each stored rating."""
    engine = open_engine.RatingEngine.from_snapshot(
        EngineSnapshot.objects.get().snapshot, load_config()
    )
    found = {}
    for state in RatingState.objects.select_related("player"):
        dates = [d for d in (state.calculated_as_of, state.last_played) if d]
        found[state.pk] = _as_stored(
            reliability_path(
                engine.reliability_path(
                    str(state.player.public_code),
                    open_engine.RatingFormat(state.rating_format),
                    as_of=max(dates),
                )
            )
        )
    return found


def _stored_paths() -> dict[int, Any]:
    return dict(RatingState.objects.values_list("pk", "reliability_path"))


def _match_updates() -> list[dict[str, Any]]:
    """What is stored for each match, without the row id and the replay."""
    return [
        dict(row)
        for row in MatchUpdate.objects.order_by("match_id", "rating_format").values(
            "match_id", "rating_format", "expected_a", "actual_a", "players"
        )
    ]


def _rows() -> list[dict[str, Any]]:
    """Every stored rating without its path, ``updated_at`` included."""
    return [
        {name: value for name, value in row.items() if name != "reliability_path"}
        for row in RatingState.objects.order_by("pk").values()
    ]


# Storing


def test_a_live_update_stores_the_path_with_the_rating() -> None:
    match: Match = MatchFactory.create(status=MatchStatus.CONFIRMED)
    participant = match.participants.first()
    assert participant is not None

    apply_rating(
        player=participant.player,
        summary=rating_summary(participant.player, rating_format="singles"),
        kind=RatingChangeKind.LIVE_UPDATE,
        match=match,
    )

    assert RatingState.objects.get().reliability_path == STORED_RELIABILITY_PATH


def test_live_updates_and_a_replay_store_the_engines_own_path() -> None:
    playing, others = _pair(), _pair()
    for match in (_singles(playing, 0), _singles(others, 1), _singles(playing, 2)):
        assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.UPDATED
    # The first pair's paths were refreshed by their second match only.
    live = _stored_paths()
    assert len(live) == 4
    assert live == _engine_paths()

    recompute_ratings(as_of=AS_OF)

    replayed = _stored_paths()
    assert replayed == _engine_paths()
    assert all(replayed[pk] != live[pk] for pk in live)


def test_a_live_update_changes_only_its_own_players_paths() -> None:
    playing, others = _pair(), _pair()
    _singles(playing, 0)
    _singles(others, 1)
    recompute_ratings(as_of=AS_OF)
    before = _stored_paths()

    match = _singles(playing, 31)
    assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.UPDATED

    after = _stored_paths()
    moved = {pk for pk in after if after[pk] != before[pk]}
    assert moved == set(
        RatingState.objects.filter(player__in=playing).values_list("pk", flat=True)
    )
    # The same update adds its own match's row, with no replay (ADR 0162).
    assert MatchUpdate.objects.get(replay=None).match_id == match.pk


# Not a rating value


def test_the_path_is_not_a_rating_value() -> None:
    assert "reliability_path" not in VALUE_FIELDS
    assert "reliability_path" not in {
        field.name for field in RatingHistory._meta.get_fields()
    }


def test_the_audit_event_does_not_hold_the_path() -> None:
    update_ratings_for_match(_singles(_pair(), 0).pk)

    for event in AuditEvent.objects.all():
        assert "reliability_path" not in str(event.before) + str(event.after)


# A path that changes alone


@pytest.fixture
def signals() -> Iterator[list[Any]]:
    received: list[Any] = []

    def receive(**kwargs: Any) -> None:
        received.append(kwargs)

    rating_changed.connect(receive)
    yield received
    rating_changed.disconnect(receive)


def test_a_path_that_changes_alone_moves_only_the_path(
    signals: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    player: Player = PlayerFactory.create()
    provenance = replay_provenance()
    replay = record_replay(provenance)
    summary = rating_summary(player, calculated_as_of=provenance.as_of)

    def apply(path: ReliabilityPath | None) -> RatingHistory | None:
        return apply_rating(
            player=player,
            summary=dataclasses.replace(summary, reliability_path=path),
            kind=RatingChangeKind.REPLAY,
            replay=replay,
        )

    assert apply(made_up_path()) is not None
    rows, events = _rows(), AuditEvent.objects.count()
    signals.clear()
    cleared: list[str] = []
    monkeypatch.setattr(services, "invalidate_on_commit", cleared.append)

    assert apply(made_up_path(matches_needed_new_contacts=5)) is None

    assert RatingState.objects.get().reliability_path == {
        **STORED_RELIABILITY_PATH,
        "matches_needed_new_contacts": 5,
    }
    assert _rows() == rows
    assert RatingHistory.objects.count() == 1
    assert AuditEvent.objects.count() == events
    assert signals == []
    assert cleared == [player_scope(player.public_code)]


def test_the_same_path_again_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for day in (0, 1):
        update_ratings_for_match(_singles(_pair(), day).pk)
    recompute_ratings(as_of=AS_OF)

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("A rating was saved.")

    monkeypatch.setattr(RatingState, "save", refuse)
    monkeypatch.setattr(services, "invalidate_on_commit", refuse)

    result = recompute_ratings(as_of=AS_OF)

    assert result.count(RecomputeChangeKind.UNCHANGED) == 4


def test_a_recompute_fills_a_rating_stored_before_the_path(
    signals: list[Any],
) -> None:
    update_ratings_for_match(_singles(_pair(), 0).pk)
    recompute_ratings(as_of=AS_OF)
    paths, rows = _stored_paths(), _rows()
    history, events = RatingHistory.objects.count(), AuditEvent.objects.count()
    updates = _match_updates()
    for state in RatingState.objects.all():
        state.reliability_path = None
        state.save(update_fields=["reliability_path"])
    signals.clear()

    planned = recompute_ratings(as_of=AS_OF, dry_run=True)
    assert set(_stored_paths().values()) == {None}
    written = recompute_ratings(as_of=AS_OF)

    assert planned.changes == written.changes
    assert written.count(RecomputeChangeKind.UNCHANGED) == 2
    assert _stored_paths() == paths
    assert _rows() == rows
    assert RatingHistory.objects.count() == history
    assert AuditEvent.objects.count() == events
    assert RatingReplay.objects.count() == 2
    assert signals == []
    # Every replay replaces the match updates, with the same values here.
    assert _match_updates() == updates
    assert set(MatchUpdate.objects.values_list("replay", flat=True)) == {
        RatingReplay.objects.latest("pk").pk
    }


# What the model accepts


def _with(**changes: Any) -> dict[str, Any]:
    return {**STORED_RELIABILITY_PATH, **changes}


def _assuming(**changes: Any) -> dict[str, Any]:
    return _with(assumed_match={**STORED_RELIABILITY_PATH["assumed_match"], **changes})


def _without(key: str) -> dict[str, Any]:
    return {
        name: value for name, value in STORED_RELIABILITY_PATH.items() if name != key
    }


def _state(path: Any) -> RatingState:
    return RatingState(
        player=PlayerFactory.create(), **state_values(), reliability_path=path
    )


@pytest.mark.parametrize(
    "path",
    [
        None,
        STORED_RELIABILITY_PATH,
        _with(matches_needed_new_contacts=None, matches_needed_same_contacts=None),
        _with(verified_matches_needed=0, connectivity_capped=True),
        _assuming(match_type="self_reported", effective_weight=0.0),
    ],
)
def test_a_valid_path_is_accepted(path: Any) -> None:
    _state(path).full_clean()


@pytest.mark.parametrize(
    "path",
    [
        {},
        [],
        "",
        "marker-7131",
        [STORED_RELIABILITY_PATH],
        _without("target"),
        _without("assumed_match"),
        _with(contacts_for_full_variety=7131),
        _with(target=float("nan")),
        _with(target=10**400),
        _with(target=True),
        _with(target="7131"),
        _with(target=None),
        _with(verified_matches_needed=None),
        _with(verified_matches_needed=-7131),
        _with(verified_matches_needed=1.0),
        _with(matches_needed_new_contacts=True),
        _with(matches_needed_same_contacts=-7131),
        _with(connectivity_capped=1),
        _with(assumed_match=None),
        _with(assumed_match={}),
        _assuming(points_to=11),
        _assuming(match_type="marker-7131"),
        _assuming(match_type=["league"]),
        _assuming(best_of=True),
        _assuming(games_played="7131"),
        _assuming(game_target=None),
        _assuming(effective_weight=float("inf")),
        _assuming(played_on="7131"),
        _assuming(played_on="20260301"),
        _assuming(played_on=None),
        _assuming(played_on=date(2026, 3, 1)),
    ],
)
def test_a_malformed_path_is_refused_without_repeating_it(path: Any) -> None:
    with pytest.raises(ValidationError) as refused:
        _state(path).full_clean()

    assert set(refused.value.message_dict) == {"reliability_path"}
    assert "7131" not in str(refused.value.message_dict)


def test_a_malformed_path_writes_nothing() -> None:
    player: Player = PlayerFactory.create()
    state = make_state(player, calculated_as_of=replay_provenance().as_of)
    replay = record_replay(replay_provenance())
    summary = rating_summary(
        player,
        calculated_as_of=replay.as_of,
        reliability_path=made_up_path(verified_matches_needed=-1),
    )

    with pytest.raises(ValidationError):
        apply_rating(
            player=player, summary=summary, kind=RatingChangeKind.REPLAY, replay=replay
        )

    state.refresh_from_db()
    assert state.reliability_path is None
    assert RatingHistory.objects.count() == 0


def test_the_stored_keys_are_the_adapters_fields() -> None:
    assert set(STORED_RELIABILITY_PATH) == {
        f.name for f in dataclasses.fields(ReliabilityPath)
    }
    assert set(STORED_RELIABILITY_PATH["assumed_match"]) == {
        f.name for f in dataclasses.fields(AssumedMatch)
    }
