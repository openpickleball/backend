"""Whether the viewer can dispute a match or withdraw a dispute (#619).

``can_dispute`` and ``can_withdraw_dispute`` on every match response say
whether ``dispute_match`` and ``withdraw_dispute`` would record something
new for the viewer. The walk at the end checks both against what the
services really do. Made-up data only.
"""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection, transaction
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.audit.services import record_event
from apps.clubs.tests.factories import OrganizerMemberFactory
from apps.events.models import Event
from apps.matches.models import (
    ConfirmationDecision,
    Match,
    MatchConfirmation,
    MatchFormat,
    MatchStatus,
)
from apps.matches.permissions import MatchActionDenied
from apps.matches.schemas import match_out, with_match_details
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import raw_update, void_for_test
from apps.matches.tests.void_dispute_builders import organizer_void
from apps.matches.workflow import (
    MatchStateError,
    confirm_match,
    dispute_match,
    dispute_void,
    resolve_dispute,
    withdraw_dispute,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

MATCHES = "/api/v1/matches/"
MY_MATCHES = "/api/v1/me/matches"
Flags = tuple[bool, bool]


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    cache.clear()


@pytest.fixture
def member(event: Event) -> User:
    """A member of ``event``'s verified Organizer, with no Player."""
    account: User = OrganizerMemberFactory.create(organizer=event.organizer).account
    return account


def _event_match(
    event: Event, member: User, players: list[Player], days: int = 0
) -> Match:
    """A confirmed Event match that ``member`` may settle."""
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON + timedelta(days=days),
        submitted_by_user=member,
        event=event,
    ).match


@pytest.fixture
def event_confirmed(event: Event, member: User, players: list[Player]) -> Match:
    return _event_match(event, member, players)


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _flags(item: dict[str, Any]) -> Flags:
    return item["can_dispute"], item["can_withdraw_dispute"]


def _act(player: Player, match: Match, action: str) -> Flags:
    response = signed_in(player.account).post(f"{MATCHES}{match.public_code}/{action}")
    assert response.status_code == 200, response.content
    return _flags(response.json())


def _read(player: Player, match: Match) -> Flags:
    response = signed_in(player.account).get(f"{MATCHES}{match.public_code}")
    assert response.status_code == 200, response.content
    return _flags(response.json())


def _listed(account: User, path: str) -> dict[str, Flags]:
    response = signed_in(account).get(path)
    assert response.status_code == 200, response.content
    return {item["code"]: _flags(item) for item in response.json()["items"]}


def _settle(match: Match, member: User) -> None:
    resolve_dispute(
        match, actor=member, outcome=MatchStatus.CONFIRMED, reason="checked"
    )


# The responses


def test_a_used_dispute_cannot_be_made_again(
    pending: Match, players: list[Player]
) -> None:
    player = players[2]
    assert _read(player, pending) == (True, False)

    assert _act(player, pending, "dispute") == (False, True)
    assert _read(player, pending) == (False, True)
    assert _act(player, pending, "withdraw-dispute") == (False, False)
    assert _act(player, pending, "confirm") == (False, False)

    assert _read(player, pending) == (False, False)
    assert _listed(player.account, MY_MATCHES) == {pending.public_code: (False, False)}


def test_a_settled_dispute_cannot_be_withdrawn(
    event_confirmed: Match, players: list[Player], member: User
) -> None:
    settled, newer = players[2], players[0]
    _act(settled, event_confirmed, "dispute")
    _settle(event_confirmed, member)
    assert _read(settled, event_confirmed) == (False, False)

    assert _act(newer, event_confirmed, "dispute") == (False, True)

    assert _read(settled, event_confirmed) == (False, False)
    refused = signed_in(settled.account).post(
        f"{MATCHES}{event_confirmed.public_code}/withdraw-dispute"
    )
    assert refused.status_code == 409
    code = event_confirmed.public_code
    for path in (MY_MATCHES, f"{MY_MATCHES}/disputes"):
        assert _listed(settled.account, path) == {code: (False, False)}
        assert _listed(newer.account, path) == {code: (False, True)}


def test_a_match_another_player_disputed_can_be_disputed(
    confirmed: Match, players: list[Player]
) -> None:
    dispute_match(confirmed, actor=players[0].account)

    assert _read(players[1], confirmed) == (True, False)


def test_a_voided_match_allows_neither(confirmed: Match, players: list[Player]) -> None:
    dispute_match(confirmed, actor=players[0].account)
    void_for_test(confirmed)

    assert _read(players[0], confirmed) == (False, False)
    assert _read(players[1], confirmed) == (False, False)


def test_a_viewer_who_did_not_play_can_do_neither(
    event_confirmed: Match, players: list[Player], member: User
) -> None:
    code = event_confirmed.public_code
    viewer = PlayerFactory.create()
    history = f"/api/v1/players/{players[0].public_code}/matches"
    assert _listed(viewer.account, history) == {code: (False, False)}

    dispute_match(event_confirmed, actor=players[0].account)

    disputes = f"{MY_MATCHES}/organizer-disputes"
    assert _listed(member, disputes) == {code: (False, False)}


def test_the_lists_use_the_same_queries_for_one_match_and_four(
    event: Event, member: User, players: list[Player]
) -> None:
    # The holds list is left out: #621 fixes its query count and tests it.
    lists = [
        (players[0].account, MY_MATCHES),
        (players[0].account, f"{MY_MATCHES}/disputes"),
        (players[0].account, f"{MY_MATCHES}/awaiting-confirmation"),
        (players[0].account, f"{MY_MATCHES}/void-disputes"),
        (member, f"{MY_MATCHES}/organizer-disputes"),
        (member, f"{MY_MATCHES}/organizer-void-disputes"),
        (member, f"/api/v1/organizer/events/{event.public_code}/matches"),
        (UserFactory.create(), f"/api/v1/players/{players[0].public_code}/matches"),
    ]

    def add(days: int) -> None:
        _event_match(event, member, players, days)
        disputed = _event_match(event, member, players, days + 10)
        dispute_match(disputed, actor=players[0].account)
        dispute_match(disputed, actor=players[2].account)
        voided = organizer_void(_event_match(event, member, players, days + 30), member)
        dispute_void(voided, actor=players[0].account)
        record_match(
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=WORKFLOW_GAMES,
            played_on=WORKFLOW_PLAYED_ON + timedelta(days=days + 20),
            submitted_by_user=players[2].account,
        )

    def counts() -> list[tuple[int, int]]:
        """Each list's matches and queries."""
        found = []
        for account, path in lists:
            client = signed_in(account)
            client.get(path)
            with CaptureQueriesContext(connection) as queries:
                response = client.get(path)
            found.append((len(response.json()["items"]), len(queries)))
        return found

    add(0)
    one = counts()
    for days in (1, 2, 3):
        add(days)
    four = counts()

    assert [items * 4 for items, _ in one] == [items for items, _ in four]
    assert all(items for items, _ in one)
    assert [queries for _, queries in one] == [queries for _, queries in four]


# The flags against the services


def _shown(match: Match, viewer: User) -> Flags:
    loaded = with_match_details(Match.objects.filter(pk=match.pk), viewer).get()
    out = match_out(loaded, viewer)
    return out.can_dispute, out.can_withdraw_dispute


def _records(
    service: Callable[..., Match],
    decision: ConfirmationDecision,
    match: Match,
    viewer: User,
) -> bool:
    """Whether ``service`` adds a row for ``viewer``. Undone afterward."""
    rows = MatchConfirmation.objects.filter(match=match, decision=decision)
    before = rows.count()
    with transaction.atomic():
        try:
            service(match, actor=viewer)
        except (MatchStateError, MatchActionDenied):
            added = False
        else:
            added = rows.count() == before + 1
        transaction.set_rollback(True)
    return added


def _does(match: Match, viewer: User) -> Flags:
    return (
        _records(dispute_match, ConfirmationDecision.DISPUTE, match, viewer),
        _records(withdraw_dispute, ConfirmationDecision.WITHDRAW, match, viewer),
    )


def _state(match: Match) -> tuple[object, ...]:
    """Everything the flags can depend on, to visit each state once."""
    rows = MatchConfirmation.objects.filter(match=match).order_by("pk")
    latest = (
        AuditEvent.objects.filter(
            action=AuditAction.MATCH_DISPUTE, target_object_id=str(match.pk)
        )
        .order_by("-pk")
        .values_list("actor_user_id", flat=True)
        .first()
    )
    decided = list(rows.values_list("player_id", "decision"))
    confirms = frozenset(p for p, d in decided if d == ConfirmationDecision.CONFIRM)
    others = tuple(row for row in decided if row[1] != ConfirmationDecision.CONFIRM)
    return Match.objects.get(pk=match.pk).status, confirms, others, latest


@pytest.mark.parametrize("start", ["pending", "event_confirmed"])
def test_the_flags_agree_with_the_services_in_every_history(
    start: str, request: pytest.FixtureRequest, players: list[Player], member: User
) -> None:
    """Every order of confirm, dispute, withdraw, and settle by two
    players, one on each team. On the Event match, confirmed from the
    start, a confirmation only adds a row, so one player's is enough."""
    match: Match = request.getfixturevalue(start)
    one, two = players[0].account, players[2].account
    viewers = [one, two, players[1].account, PlayerFactory.create().account]
    steps: list[Callable[[], object]] = [
        lambda service=service, actor=actor: service(match, actor=actor)  # type: ignore[misc]
        for service in (confirm_match, dispute_match, withdraw_dispute)
        for actor in (one, two)
    ]
    if start == "event_confirmed":
        del steps[1]
        steps += [
            lambda: _settle(match, member),
            lambda: resolve_dispute(
                match, actor=member, outcome=MatchStatus.VOIDED, reason="wrong"
            ),
        ]
    seen: set[tuple[object, ...]] = set()
    flags: set[Flags] = set()

    def walk() -> None:
        state = _state(match)
        if state in seen:
            return
        seen.add(state)
        for viewer in viewers:
            shown = _shown(match, viewer)
            assert shown == _does(match, viewer), state
            flags.add(shown)
        for step in steps:
            with transaction.atomic():
                try:
                    step()
                except (MatchStateError, MatchActionDenied):
                    pass
                else:
                    walk()
                transaction.set_rollback(True)

    walk()

    assert flags == {(True, False), (False, True), (False, False)}
    assert len(seen) > 20


@pytest.mark.parametrize("opener", ["no event", "no account", "no row", "earlier row"])
def test_the_flags_agree_on_rows_written_outside_the_services(
    event_confirmed: Match, players: list[Player], member: User, opener: str
) -> None:
    """Without a known opening row nobody can withdraw (fail closed). When
    the event names a player whose only dispute row is from an earlier
    period, that row opens the period."""
    match = event_confirmed
    if opener == "no event":
        MatchConfirmation.objects.create(
            match=match, player=players[0], decision=ConfirmationDecision.DISPUTE
        )
    else:
        dispute_match(match, actor=players[0].account)
        _settle(match, member)
        actor = {
            "no account": None,
            "no row": players[1].account,
            "earlier row": players[0].account,
        }[opener]
        with transaction.atomic():
            record_event(
                action=AuditAction.MATCH_DISPUTE,
                target=match,
                before={"status": MatchStatus.CONFIRMED},
                after={"status": MatchStatus.DISPUTED},
                actor=actor,
            )
    raw_update(match, status=MatchStatus.DISPUTED)

    for player in players:
        assert _shown(match, player.account) == _does(match, player.account)
    assert _shown(match, players[0].account) == (False, opener == "earlier row")


def test_a_player_with_no_dispute_row_can_dispute_an_unknown_period(
    confirmed: Match, players: list[Player]
) -> None:
    raw_update(confirmed, status=MatchStatus.DISPUTED)

    assert _shown(confirmed, players[0].account) == (True, False)
