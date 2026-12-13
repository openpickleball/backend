"""Rating events written by the real rating services (#85, ADR 0135).

Each test runs ``apply_rating``, the live update, or the replay, never
the receiver. Made-up data only.
"""

from datetime import date
from typing import Any

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext, override_settings
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.matches.models import Match, MatchFormat, RatingFormat, Team
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import direct_application, raw_update
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import approved_application
from apps.platform_links import services as links
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import (
    RatingChangeKind,
    RatingHistory,
    RatingState,
    ReplayReason,
)
from apps.ratings.services import (
    ReplayOutcome,
    apply_rating,
    record_replay,
    replay_ratings,
    request_replay,
)
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import rating_summary, replay_provenance
from apps.webhooks import outbox
from apps.webhooks.models import WebhookEvent
from apps.webhooks.tests.builders import PLATFORM_ID, endpoint_for, link_player

pytestmark = pytest.mark.django_db

KEYS = {
    "player",
    "rating_format",
    "old_rating",
    "old_reliability",
    "rating",
    "reliability",
    "reliability_level",
    "imported_reliability",
    "provisional",
    "established",
    "official",
    "demonstration",
    "spec_version",
    "updated_at",
    "match",
}


@pytest.fixture
def application() -> PartnerApplication:
    return approved_application()


@pytest.fixture
def player(application: PartnerApplication) -> Player:
    """A player linked to ``application``, which wants every event."""
    made: Player = PlayerFactory.create()
    endpoint_for(application)
    link_player(application, made)
    return made


def _live(player: Player, *, match: Match | None = None, **summary: Any) -> Match:
    """A live update of ``player`` from ``match`` or a new one."""
    if match is None:
        match, _ = saved_match(
            match_format=MatchFormat.SINGLES,
            players={Team.A: [player], Team.B: [PlayerFactory.create()]},
        )
    values: dict[str, Any] = {"rating_format": str(match.rating_format)}
    values.update(summary)
    assert apply_rating(
        player=player,
        summary=rating_summary(player, **values),
        kind=RatingChangeKind.LIVE_UPDATE,
        match=match,
        delta=0.1,
    )
    return match


def _replayed(player: Player, as_of: date, **summary: Any) -> RatingHistory | None:
    """A replay change of ``player`` in singles, as of ``as_of``."""
    replay = record_replay(provenance=replay_provenance(as_of=as_of))
    return apply_rating(
        player=player,
        summary=rating_summary(
            player, rating_format="singles", calculated_as_of=as_of, **summary
        ),
        kind=RatingChangeKind.REPLAY,
        replay=replay,
    )


def _data() -> list[dict[str, Any]]:
    """Every stored event's data, and forget them."""
    events = list(WebhookEvent.objects.order_by("pk"))
    assert all(event.event_type == "rating.updated" for event in events)
    WebhookEvent.objects.all().delete()
    return [event.payload["data"] for event in events]


def test_a_first_rating_is_one_event(player: Player) -> None:
    _live(player, rating=3.512, reliability=41.5)

    event = WebhookEvent.objects.get()
    assert (event.player, event.match) == (player, None)
    [data] = _data()
    assert set(data) == KEYS
    assert data["player"] == player.public_code
    assert data["rating_format"] == "singles"
    assert (data["old_rating"], data["old_reliability"]) == (None, None)
    assert (data["rating"], data["reliability"]) == (3.512, 41.5)
    assert data["provisional"] is True
    assert data["demonstration"] is True
    # The application did not submit the match, so it is not named.
    assert data["match"] is None


def test_a_later_rating_carries_the_old_pair(player: Player) -> None:
    _live(player, rating=3.5, reliability=20.0)
    _data()

    _live(player, rating=3.6, reliability=25.0)

    [data] = _data()
    assert (data["old_rating"], data["old_reliability"]) == (3.5, 20.0)
    assert (data["rating"], data["reliability"]) == (3.6, 25.0)


def test_the_event_names_a_match_the_application_submitted(
    player: Player, application: PartnerApplication
) -> None:
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [PlayerFactory.create()]},
        submitted_by_user=None,
        submitted_by_application=application,
    )
    other = approved_application()
    endpoint_for(other)
    link_player(other, player)

    _live(player, match=match)

    events = WebhookEvent.objects.order_by("pk")
    assert [event.payload["data"]["match"] for event in events] == [
        match.public_code,
        None,
    ]
    # The row is linked to the match only when its body names it.
    assert [event.match for event in events] == [match, None]
    # Two applications cannot match up what they were sent.
    assert len({event.event_id for event in events}) == 2


def test_a_waiting_event_keeps_a_match_still_readable(
    player: Player, application: PartnerApplication
) -> None:
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [PlayerFactory.create()]},
        submitted_by_user=None,
        submitted_by_application=application,
    )
    _live(player, match=match)
    before = WebhookEvent.objects.get()

    assert outbox.recheck_event(before.pk) is True

    after = WebhookEvent.objects.get()
    assert (after.payload, after.match) == (before.payload, match)


def test_a_replay_that_changes_nothing_shown_is_no_event(player: Player) -> None:
    _replayed(player, date(2026, 3, 30))
    _data()

    assert _replayed(player, date(2026, 3, 31)) is not None

    assert _data() == []


def test_a_change_not_shown_asks_for_no_endpoint(player: Player) -> None:
    _replayed(player, date(2026, 3, 30))
    with CaptureQueriesContext(connection) as queries:
        _replayed(player, date(2026, 3, 31))

    assert not [q for q in queries if "webhooks_" in q["sql"]]


def test_a_replay_change_names_no_match(player: Player) -> None:
    _live(player, rating=3.5)
    _data()

    _replayed(player, date(2026, 3, 31), rating=3.4)

    [data] = _data()
    assert (data["old_rating"], data["rating"]) == (3.5, 3.4)
    assert data["provisional"] is False
    assert data["match"] is None


@pytest.mark.parametrize(
    "rating_format",
    [RatingFormat.MIXED_DOUBLES, RatingFormat.DOUBLES_MEN, RatingFormat.DOUBLES_WOMEN],
)
def test_a_category_stat_is_never_sent(
    player: Player, rating_format: RatingFormat
) -> None:
    partner, *others = [PlayerFactory.create() for _ in range(3)]
    match, _ = saved_match(
        players={Team.A: [player, partner], Team.B: others},
        rating_format=rating_format,
    )

    _live(player, match=match)

    assert RatingState.objects.filter(player=player).exists()
    assert _data() == []


def test_a_player_who_removed_the_app_is_in_no_more_events(
    player: Player, application: PartnerApplication
) -> None:
    _live(player, rating=3.5)
    _data()

    links.remove_player_link(application, player.account)
    _live(player, rating=3.6)

    assert _data() == []


def test_a_rolled_back_rating_leaves_no_event(player: Player) -> None:
    with transaction.atomic():
        _live(player)
        assert WebhookEvent.objects.count() == 1
        transaction.set_rollback(True)

    assert WebhookEvent.objects.count() == 0


def test_no_event_holds_a_name_or_a_platform_id(player: Player) -> None:
    _live(player)

    stored = str(WebhookEvent.objects.get().payload)

    assert player.first_name not in stored
    assert player.last_name not in stored
    assert PLATFORM_ID not in stored


@override_settings(OPEN_RATING_SPEC_VERSION="1.0.0rc1")
def test_a_submitted_match_then_a_replay_that_drops_it(
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    """The whole path: submit, live update, then a replay that no longer
    counts the match and removes the rating."""
    application = direct_application(trial=False)
    endpoint_for(application)
    player, opponent = PlayerFactory.create(), PlayerFactory.create()
    link_player(application, player)

    with django_capture_on_commit_callbacks(execute=True):
        match = record_match(
            format=MatchFormat.SINGLES,
            team_a=[player],
            team_b=[opponent],
            games=((11, 4), (11, 6)),
            played_on=WORKFLOW_PLAYED_ON,
            match_type="tournament",
            submitted_by_application=application,
            external_id="made-up-1",
        ).match

    confirmed, rated = WebhookEvent.objects.order_by("pk")
    assert confirmed.event_type == "match.confirmed"
    first = rated.payload["data"]
    state = RatingState.objects.get(player=player)
    assert (first["rating"], first["reliability"]) == (state.rating, state.reliability)
    assert first["match"] == match.public_code
    WebhookEvent.objects.all().delete()

    # A raw write: only the replay's own event is under test here.
    raw_update(match, status="voided")
    request_replay(WORKFLOW_PLAYED_ON, ReplayReason.VOID)
    assert replay_ratings() == ReplayOutcome.REPLAYED

    [data] = _data()
    assert set(data) == KEYS
    assert (data["old_rating"], data["old_reliability"]) == (
        first["rating"],
        first["reliability"],
    )
    for name in (
        "rating",
        "reliability",
        "reliability_level",
        "imported_reliability",
        "provisional",
        "established",
        "match",
    ):
        assert data[name] is None
