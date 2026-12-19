"""What each network count counts, and what it leaves out (#580, ADR 0143).

Each definition starts from exactly 10 records, the floor, so leaving one
out turns the stored count to null. Made-up data only.
"""

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from apps.accounts.deletion import delete_account
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import OrganizerFactory, verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import FlagReason, Match, MatchFlag, MatchStatus
from apps.matches.tests.factories import MatchFactory, raw_update
from apps.network.models import COUNT_FIELDS, NetworkSnapshot
from apps.network.services import refresh_network_snapshot
from apps.partners.approval import revoke_application, suspend_application
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approved_application,
    reviewer,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.factories import make_replay, make_state

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 6, 30, 23, 30, tzinfo=UTC)
TODAY = date(2026, 6, 30)


@pytest.fixture(autouse=True)
def _fixed_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("apps.network.services.timezone.now", lambda: NOW)


def _refreshed() -> NetworkSnapshot:
    refresh_network_snapshot()
    return NetworkSnapshot.objects.get()


def _match(**values: Any) -> Match:
    match: Match = MatchFactory.create(
        **{
            "status": MatchStatus.CONFIRMED,
            "played_on": TODAY,
            "participants": False,
            "games": False,
            **values,
        }
    )
    return match


def _matches(count: int, **values: Any) -> list[Match]:
    return [_match(**values) for _ in range(count)]


# The snapshot


def test_an_empty_network_stores_no_count_and_no_replay() -> None:
    snapshot = _refreshed()

    assert snapshot.pk == 1
    assert snapshot.generated_at == NOW
    assert [getattr(snapshot, name) for name in COUNT_FIELDS] == [None] * 7
    assert snapshot.last_replay_as_of is None
    assert snapshot.last_replay_config_version == ""
    assert snapshot.last_replay_config_fingerprint == ""


def test_a_refresh_replaces_the_one_row(monkeypatch: pytest.MonkeyPatch) -> None:
    matches = _matches(10)
    assert _refreshed().matches_total == 10

    later = NOW + timedelta(minutes=15)
    monkeypatch.setattr("apps.network.services.timezone.now", lambda: later)
    raw_update(matches[0], status=MatchStatus.VOIDED)
    snapshot = _refreshed()

    assert snapshot.generated_at == later
    assert snapshot.matches_total is None


def test_the_stored_count_is_rounded_down_and_the_log_holds_no_count(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _matches(19)

    with caplog.at_level(logging.INFO, logger="apps.network"):
        snapshot = _refreshed()

    assert snapshot.matches_total == 10
    assert [record.getMessage() for record in caplog.records] == [
        "Network snapshot refreshed."
    ]


# Matches


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_only_a_confirmed_match_counts(status: str) -> None:
    matches = _matches(10)
    snapshot = _refreshed()
    assert (snapshot.matches_total, snapshot.matches_last_30_days) == (10, 10)

    raw_update(matches[0], status=status)

    snapshot = _refreshed()
    assert (snapshot.matches_total, snapshot.matches_last_30_days) == (None, None)


def test_a_match_held_as_a_possible_duplicate_does_not_count() -> None:
    matches = _matches(11)
    MatchFlag.objects.create(
        match=matches[0],
        reason=FlagReason.POSSIBLE_DUPLICATE,
        duplicate_of=matches[1],
    )

    snapshot = _refreshed()

    # Both are held, so 9 count.
    assert (snapshot.matches_total, snapshot.matches_last_30_days) == (None, None)


def test_the_window_starts_29_days_ago_by_the_date_played() -> None:
    _matches(9)
    edge = _match(played_on=TODAY - timedelta(days=29))
    assert _refreshed().matches_last_30_days == 10

    raw_update(edge, played_on=TODAY - timedelta(days=30))

    snapshot = _refreshed()
    assert snapshot.matches_last_30_days is None
    assert snapshot.matches_total == 10


def test_a_match_dated_tomorrow_in_utc_is_in_the_window() -> None:
    # Just played in a time zone ahead of UTC.
    _matches(9)
    _match(played_on=TODAY + timedelta(days=1))

    snapshot = _refreshed()

    assert (snapshot.matches_total, snapshot.matches_last_30_days) == (10, 10)


# Rated players


def _rated(count: int, **values: Any) -> list[Player]:
    players = [PlayerFactory.create() for _ in range(count)]
    for player in players:
        make_state(player, **values)
    return players


@pytest.mark.parametrize(
    ("rating_format", "counted", "other"),
    [
        ("singles", "players_rated_singles", "players_rated_doubles"),
        ("doubles", "players_rated_doubles", "players_rated_singles"),
    ],
)
def test_rated_players_are_counted_in_each_official_rating(
    rating_format: str, counted: str, other: str
) -> None:
    # Not established and provisional: still a rating.
    players = _rated(
        9,
        rating_format=rating_format,
        established=False,
        live_updates_since_recalculation=1,
    )
    last: Player = PlayerFactory.create()
    # A category stat is not an official rating.
    make_state(last, rating_format="mixed_doubles")
    assert getattr(_refreshed(), counted) is None

    make_state(last, rating_format=rating_format)

    snapshot = _refreshed()
    assert getattr(snapshot, counted) == 10
    assert getattr(snapshot, other) is None

    account = players[0].account
    account.is_active = False
    account.save(update_fields=["is_active"])
    assert getattr(_refreshed(), counted) is None


def test_a_deleted_account_is_not_a_rated_player() -> None:
    players = _rated(10, rating_format="singles")
    assert _refreshed().players_rated_singles == 10

    delete_account(players[0].account, actor=players[0].account)

    assert Player.objects.filter(pk=players[0].pk).exists()
    assert _refreshed().players_rated_singles is None


# Organizers and Events


def _unverify(organizer: Organizer) -> None:
    Organizer.objects.filter(pk=organizer.pk).update(verified_at=None, verified_by=None)


def _events(organizers: list[Organizer]) -> list[Event]:
    """One Event for each Organizer, each with one match played today."""
    events: list[Event] = [
        EventFactory.create(organizer=organizer) for organizer in organizers
    ]
    for event in events:
        _match(event=event)
    return events


def test_active_organizers_and_events_are_counted_once_each() -> None:
    organizers = [verified_organizer() for _ in range(9)]
    events = _events(organizers)
    # A second match and a second Event add no Organizer, and the second
    # match adds no Event.
    _match(event=events[0])
    second: Event = EventFactory.create(organizer=organizers[0])
    _match(event=second)

    snapshot = _refreshed()

    assert snapshot.events_active_last_30_days == 10
    assert snapshot.organizers_active_last_30_days is None

    _events([verified_organizer()])
    assert _refreshed().organizers_active_last_30_days == 10


def test_an_organizer_not_verified_now_is_not_counted() -> None:
    organizers = [verified_organizer() for _ in range(10)]
    _events(organizers)
    assert _refreshed().organizers_active_last_30_days == 10

    _unverify(organizers[0])

    snapshot = _refreshed()
    assert snapshot.organizers_active_last_30_days is None
    # Its Event's match still counts, so the Event does too.
    assert snapshot.events_active_last_30_days == 10


@pytest.mark.parametrize(
    "change",
    [
        {"played_on": TODAY - timedelta(days=30)},
        {"status": MatchStatus.VOIDED},
        {"status": MatchStatus.PENDING},
    ],
)
def test_an_event_needs_a_counted_match_in_the_window(change: dict[str, Any]) -> None:
    events = _events([verified_organizer() for _ in range(10)])
    raw_update(Match.objects.get(event=events[0]), played_on=TODAY - timedelta(days=29))
    snapshot = _refreshed()
    assert snapshot.events_active_last_30_days == 10
    assert snapshot.organizers_active_last_30_days == 10

    raw_update(Match.objects.get(event=events[0]), **change)

    snapshot = _refreshed()
    assert snapshot.events_active_last_30_days is None
    assert snapshot.organizers_active_last_30_days is None


def test_an_event_with_no_match_is_not_active() -> None:
    _events([OrganizerFactory.create() for _ in range(9)])
    EventFactory.create(start_date=TODAY, end_date=TODAY)

    assert _refreshed().events_active_last_30_days is None


# Partner Applications


def _approved(count: int) -> list[PartnerApplication]:
    return [approved_application() for _ in range(count)]


def test_an_unapproved_application_is_not_counted() -> None:
    _approved(9)
    unapproved = PartnerApplicationFactory.create()
    # Left out because it is unapproved, not because it is sandbox only.
    PartnerApplication.objects.filter(pk=unapproved.pk).update(is_sandbox=False)
    assert _refreshed().partner_applications_approved is None

    _approved(1)
    assert _refreshed().partner_applications_approved == 10


def test_a_suspended_application_is_not_counted() -> None:
    applications = _approved(10)
    assert _refreshed().partner_applications_approved == 10

    suspend_application(applications[0], actor=reviewer(), reason="Made-up reason.")

    assert _refreshed().partner_applications_approved is None


def test_a_revoked_application_is_not_counted() -> None:
    applications = _approved(10)

    revoke_application(applications[0], actor=reviewer(), reason="Made-up reason.")

    assert _refreshed().partner_applications_approved is None


def test_a_sandbox_application_is_not_counted() -> None:
    applications = _approved(10)

    PartnerApplication.objects.filter(pk=applications[0].pk).update(is_sandbox=True)

    assert _refreshed().partner_applications_approved is None


# The last replay


def test_the_last_replay_is_stored_as_it_is() -> None:
    make_replay(
        as_of=date(2026, 6, 29), config_version="1.0.0", config_fingerprint="a1"
    )
    # Recorded last, with an older as_of: the last replay is the last row.
    make_replay(
        as_of=date(2026, 6, 28), config_version="1.1.0", config_fingerprint="b2"
    )

    snapshot = _refreshed()

    assert snapshot.last_replay_as_of == date(2026, 6, 28)
    assert snapshot.last_replay_config_version == "1.1.0"
    assert snapshot.last_replay_config_fingerprint == "b2"
