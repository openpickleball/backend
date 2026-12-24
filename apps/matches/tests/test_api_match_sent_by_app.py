"""The name of the app that sent a direct match, on match reads (#561,
ADR 0128).

``MatchOut.sent_by_app`` holds the app's name for a direct match (no
Event, an application submitter), and is null for every other match: an
Event match an app sent, an Event match from a member, a player's own
report, and a report an app's Event submission confirmed. It follows the
match, not the app's state: a suspended, revoked, or withdrawn app's
name still shows, and a renamed app shows its new name. No viewer rule
is added. Made-up data only.
"""

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from pytest_django import DjangoAssertNumQueries

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import MemberRole
from apps.clubs.tests.factories import (
    ClubFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, MatchStatus, MatchType
from apps.matches.schemas import match_out, with_match_details
from apps.matches.services import record_match
from apps.matches.tests.factories import (
    DoublesMatchFactory,
    direct_application,
    end_direct_trial_for_test,
    mark_confirmed,
)
from apps.matches.workflow import (
    confirm_match,
    dispute_match,
    edit_match,
)
from apps.partners.approval import (
    revoke_application,
    suspend_application,
    withdraw_direct,
)
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import OrganizerApplicationGrantFactory, reviewer
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

PLAYED_ON = date(2026, 6, 1)
GAMES = ((11, 7), (11, 9))
OTHER_GAMES = ((11, 5), (11, 6))
# Fixed made-up values, so nothing else in a response can contain them.
APP_NAME = "Zanzibarro Quillfeather Ladder"
NEW_NAME = "Wexelby Thrumwick Ladder"
CLIENT_ID = "made-up-client-vexmoor-4417"
REASON = "Made-up review reason."


@pytest.fixture
def app() -> PartnerApplication:
    return direct_application(name=APP_NAME, client_id=CLIENT_ID)


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _record(players: list[Player], **kwargs: Any) -> Match:
    values: dict[str, Any] = {
        "format": MatchFormat.DOUBLES,
        "team_a": players[:2],
        "team_b": players[2:],
        "games": GAMES,
        "played_on": PLAYED_ON,
    }
    return record_match(**{**values, **kwargs}).match


def _direct(app: PartnerApplication, players: list[Player], **kwargs: Any) -> Match:
    return _record(
        players,
        submitted_by_application=app,
        **{"match_type": MatchType.LEAGUE, **kwargs},
    )


def _granted_event(app: PartnerApplication) -> Event:
    event: Event = EventFactory.create(organizer=verified_organizer())
    OrganizerApplicationGrantFactory.create(organizer=event.organizer, application=app)
    return event


def _member(event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(
        organizer=event.organizer, account=account, role=MemberRole.MATCH_MANAGER
    )
    return account


def _confirm(match: Match, players: list[Player]) -> None:
    confirm_match(match, actor=players[0].account)
    confirm_match(match, actor=players[2].account)


def _read(player: Player, match: Match) -> dict[str, Any]:
    response = signed_in(player.account).get(f"/api/v1/matches/{match.public_code}")
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


def _items(account: Any, path: str) -> list[dict[str, Any]]:
    response = signed_in(account).get(path)
    assert response.status_code == 200
    items: list[dict[str, Any]] = response.json()["items"]
    return items


# One match: which matches carry the name.


def test_a_direct_match_shows_the_name_of_the_app_that_sent_it(
    app: PartnerApplication, players: list[Player]
) -> None:
    match = _direct(app, players)

    body = _read(players[0], match)

    assert body["sent_by_app"] == {"name": APP_NAME}
    assert body["event"] is None
    assert body["club"] is None


def test_a_direct_match_with_a_club_shows_it_too(app: PartnerApplication) -> None:
    match = DoublesMatchFactory.create(
        direct=True, submitted_by_application=app, club=ClubFactory.create()
    )
    participant = match.participants.first()
    assert participant is not None

    body = _read(participant.player, match)

    assert body["club"] is not None
    assert body["sent_by_app"] == {"name": APP_NAME}


def test_an_event_match_the_app_sent_shows_no_app(
    app: PartnerApplication, players: list[Player]
) -> None:
    match = _record(players, submitted_by_application=app, event=_granted_event(app))

    body = _read(players[0], match)

    assert body["event"] is not None
    assert body["sent_by_app"] is None


def test_an_event_match_a_member_recorded_shows_no_app(players: list[Player]) -> None:
    event = EventFactory.create(organizer=verified_organizer())
    match = _record(players, submitted_by_user=_member(event), event=event)

    assert _read(players[0], match)["sent_by_app"] is None


def test_a_self_reported_match_shows_no_app(players: list[Player]) -> None:
    match = _record(players, submitted_by_user=players[0].account)

    body = _read(players[0], match)

    assert (body["event"], body["club"], body["sent_by_app"]) == (None, None, None)


def test_a_self_report_the_apps_event_submission_confirmed_shows_no_app(
    app: PartnerApplication, players: list[Player]
) -> None:
    match = _record(players, submitted_by_user=players[0].account)
    confirmed = _record(
        players, submitted_by_application=app, event=_granted_event(app)
    )
    assert confirmed.pk == match.pk
    assert confirmed.status == MatchStatus.CONFIRMED

    assert _read(players[0], match)["sent_by_app"] is None


def test_the_response_holds_no_client_id_and_no_row_id(
    app: PartnerApplication, players: list[Player]
) -> None:
    match = _direct(app, players)

    response = signed_in(players[0].account).get(f"/api/v1/matches/{match.public_code}")

    assert set(response.json()["sent_by_app"]) == {"name"}
    assert CLIENT_ID not in response.content.decode()


# Who sees it: whoever the response already shows the match to.


def test_another_account_sees_it_only_once_the_match_is_confirmed(
    app: PartnerApplication, players: list[Player]
) -> None:
    match = _direct(app, players)
    viewer = PlayerFactory.create().account
    path = f"/api/v1/players/{players[0].public_code}/matches"
    assert _items(viewer, path) == []

    _confirm(match, players)

    (item,) = _items(viewer, path)
    assert item["code"] == match.public_code
    assert item["sent_by_app"] == {"name": APP_NAME}


def test_an_inactive_players_history_stays_hidden(
    app: PartnerApplication, players: list[Player]
) -> None:
    match = _direct(app, players)
    _confirm(match, players)
    account = players[0].account
    account.is_active = False
    account.save(update_fields=["is_active"])

    response = signed_in(PlayerFactory.create().account).get(
        f"/api/v1/players/{players[0].public_code}/matches"
    )

    assert response.status_code == 404
    assert APP_NAME not in response.content.decode()


def test_a_non_participant_gets_no_single_read(
    app: PartnerApplication, players: list[Player]
) -> None:
    match = _direct(app, players)

    response = signed_in(PlayerFactory.create().account).get(
        f"/api/v1/matches/{match.public_code}"
    )

    assert response.status_code == 404


# Lists and the answers of a player's actions.


def test_my_matches_shows_the_app_on_the_direct_match_only(
    app: PartnerApplication, players: list[Player]
) -> None:
    direct = _direct(app, players)
    own = _record(
        players,
        submitted_by_user=players[0].account,
        played_on=PLAYED_ON + timedelta(days=1),
    )

    items = _items(players[0].account, "/api/v1/me/matches")

    assert {item["code"]: item["sent_by_app"] for item in items} == {
        direct.public_code: {"name": APP_NAME},
        own.public_code: None,
    }


def test_the_awaiting_confirmation_list_shows_the_app(
    app: PartnerApplication, players: list[Player]
) -> None:
    _direct(app, players)

    (item,) = _items(players[0].account, "/api/v1/me/matches/awaiting-confirmation")

    assert item["sent_by_app"] == {"name": APP_NAME}


def test_my_disputes_shows_the_app(
    app: PartnerApplication, players: list[Player]
) -> None:
    dispute_match(_direct(app, players), actor=players[0].account)

    (item,) = _items(players[0].account, "/api/v1/me/matches/disputes")

    assert item["sent_by_app"] == {"name": APP_NAME}


def test_the_holds_list_shows_the_app_under_match(
    app: PartnerApplication, players: list[Player]
) -> None:
    own = mark_confirmed(_record(players, submitted_by_user=players[0].account))
    direct = _direct(app, players, games=OTHER_GAMES)

    items = _items(players[0].account, "/api/v1/me/matches/holds")

    shown = {item["match"]["code"]: item["match"]["sent_by_app"] for item in items}
    assert shown == {direct.public_code: {"name": APP_NAME}, own.public_code: None}


def test_the_event_side_lists_show_no_app(
    app: PartnerApplication, players: list[Player]
) -> None:
    event = _granted_event(app)
    match = _record(players, submitted_by_application=app, event=event)
    member = _member(event)

    (listed,) = _items(member, f"/api/v1/organizer/events/{event.public_code}/matches")
    dispute_match(match, actor=players[0].account)
    (disputed,) = _items(member, "/api/v1/me/matches/organizer-disputes")

    for item in (listed, disputed):
        assert item["code"] == match.public_code
        assert item["sent_by_app"] is None


@pytest.mark.parametrize("action", ["confirm", "dispute"])
def test_a_players_action_answers_with_the_app(
    action: str, app: PartnerApplication, players: list[Player]
) -> None:
    match = _direct(app, players)

    response = signed_in(players[0].account).post(
        f"/api/v1/matches/{match.public_code}/{action}"
    )

    assert response.status_code == 200
    assert response.json()["sent_by_app"] == {"name": APP_NAME}


def test_a_vouch_answers_with_the_app(
    app: PartnerApplication, players: list[Player]
) -> None:
    _record(players, submitted_by_user=players[0].account)
    direct = _direct(app, players, games=OTHER_GAMES)

    response = signed_in(players[0].account).post(
        f"/api/v1/matches/{direct.public_code}/vouch"
    )

    assert response.status_code == 200
    assert response.json()["sent_by_app"] == {"name": APP_NAME}


# The app's state never hides who sent the match.


def _suspend(app: PartnerApplication) -> None:
    suspend_application(app, actor=reviewer(), reason=REASON)


def _revoke(app: PartnerApplication) -> None:
    revoke_application(app, actor=reviewer(), reason=REASON)


def _withdraw(app: PartnerApplication) -> None:
    withdraw_direct(app, actor=reviewer(), reason=REASON)


@pytest.mark.parametrize("end", [_suspend, _revoke, _withdraw])
def test_the_name_still_shows_after_the_app_loses_its_approval(
    end: Callable[[PartnerApplication], None],
    app: PartnerApplication,
    players: list[Player],
) -> None:
    match = _direct(app, players)

    end(app)

    assert _read(players[0], match)["sent_by_app"] == {"name": APP_NAME}


def _rename(app: PartnerApplication, name: str) -> None:
    """A staff edit in the admin, open again once the approval is withdrawn."""
    _withdraw(app)
    app.name = name
    app.save(update_fields=["name"])


def test_a_renamed_app_shows_its_new_name_on_old_matches(
    app: PartnerApplication, players: list[Player]
) -> None:
    match = _direct(app, players)

    _rename(app, NEW_NAME)

    assert _read(players[0], match)["sent_by_app"] == {"name": NEW_NAME}


def test_a_blank_name_is_still_an_app_and_never_null(
    app: PartnerApplication, players: list[Player]
) -> None:
    """Null would say the players reported the match themselves."""
    match = _direct(app, players)

    _rename(app, "")

    assert _read(players[0], match)["sent_by_app"] == {"name": ""}


def test_the_apps_correction_and_the_match_it_voided_both_show_it(
    app: PartnerApplication, players: list[Player]
) -> None:
    match = _direct(app, players)
    end_direct_trial_for_test(app)

    corrected = edit_match(
        match,
        actor=app,
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=OTHER_GAMES,
        played_on=PLAYED_ON,
    )

    assert corrected.pk != match.pk
    old = _read(players[0], match)
    assert old["status"] == MatchStatus.VOIDED
    assert old["sent_by_app"] == {"name": APP_NAME}
    assert _read(players[0], corrected)["sent_by_app"] == {"name": APP_NAME}


# Cost, and what the query loads.


def test_match_out_reads_the_app_already_loaded(
    app: PartnerApplication,
    players: list[Player],
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    match = _direct(app, players)
    viewer = players[0].account
    loaded = with_match_details(Match.objects.filter(pk=match.pk), viewer).get()

    with django_assert_num_queries(0):
        out = match_out(loaded, viewer)

    assert out.sent_by_app is not None
    assert out.sent_by_app.name == APP_NAME


def test_loading_reads_the_apps_name_and_no_other_column(
    app: PartnerApplication, players: list[Player]
) -> None:
    """Never the stored client secrets, hashed or not."""
    _direct(app, players)

    with CaptureQueriesContext(connection) as captured:
        list(with_match_details(Match.objects.all(), players[0].account))

    sql = " ".join(query["sql"] for query in captured.captured_queries)
    table = f'"{PartnerApplication._meta.db_table}"'
    read = {
        field.column
        for field in PartnerApplication._meta.concrete_fields
        if f'{table}."{field.column}"' in sql
    }
    # The id is the join's.
    assert read == {"id", "name"}
    assert "client_secret" not in sql


# Query counts measured on main before the field was added (#561), and the one
# query that has since loaded every page's void disputes (#586). A player's
# history has also gained the one that reads the page's rating changes (#787).
MAIN_QUERIES = {
    "/api/v1/me/matches": 12,
    "/api/v1/me/matches/awaiting-confirmation": 11,
    "/api/v1/me/matches/disputes": 11,
}
MAIN_HISTORY_QUERIES = 12


def _mixed(app: PartnerApplication, event: Event, viewer: Player, sets: int) -> None:
    """``sets`` times, in each of three states, one direct, one Event, and
    one self-reported match of ``viewer``."""
    member = _member(event)
    sources: list[dict[str, Any]] = [
        {"submitted_by_application": app, "match_type": MatchType.LEAGUE},
        {"submitted_by_application": app, "event": event},
        {"submitted_by_user": viewer.account},
        {"submitted_by_user": member, "event": event},
    ]
    for number in range(sets * len(sources)):
        for state in (MatchStatus.PENDING, MatchStatus.CONFIRMED, MatchStatus.DISPUTED):
            team = [viewer, *(PlayerFactory.create() for _ in range(3))]
            match = _record(team, **sources[number % len(sources)])
            if state == MatchStatus.CONFIRMED and match.status == MatchStatus.PENDING:
                _confirm(match, team)
            if state == MatchStatus.DISPUTED:
                dispute_match(match, actor=viewer.account)


def _queries(account: User, path: str) -> int:
    client = signed_in(account)
    cache.clear()
    with CaptureQueriesContext(connection) as captured:
        response = client.get(path)
    assert response.status_code == 200
    assert response.json()["items"]
    return len(captured.captured_queries)


@pytest.mark.parametrize("sets", [1, 2])
def test_a_mixed_page_takes_the_queries_it_took_before(
    sets: int, app: PartnerApplication
) -> None:
    viewer = PlayerFactory.create()
    _mixed(app, _granted_event(app), viewer, sets)

    counts = {path: _queries(viewer.account, path) for path in MAIN_QUERIES}
    history = _queries(
        PlayerFactory.create().account, f"/api/v1/players/{viewer.public_code}/matches"
    )

    assert counts == MAIN_QUERIES
    assert history == MAIN_HISTORY_QUERIES
