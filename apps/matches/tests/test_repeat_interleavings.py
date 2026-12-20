"""Two trusted senders report the same teams on one day, in any order
(#712, ADR 0148). Made-up data only.

Each case sends every interleaving of the two senders' matches through
``record_match`` and settles each refusal, as the submission paths do.
Whatever the order, the matches that count are never more than one of the
two senders reported. When both sent the same matches, each counts once.
"""

import itertools
from collections.abc import Callable, Iterator, Sequence

import pytest

from apps.events.models import Event
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    S3,
    AppSender,
    Games,
    ResultsSheet,
    an_event,
    attempt,
    counted,
    direct_sender,
    event_sender,
    four_players,
    live,
    member_of,
    open_holds,
)
from apps.players.models import Player

pytestmark = pytest.mark.django_db

Set = tuple[Games, ...]
# Sends one sender's match number ``index`` for four players.
Send = Callable[[Sequence[Player], int], object]


def _app(app: AppSender, games: Set) -> Send:
    """Each match has one external ID, which a match sent again keeps."""
    return lambda players, index: attempt(
        lambda: app.send(players, games[index], f"{players[0].pk}-{index}")
    )


def _file(event: Event, games: Set) -> Send:
    """One results file per four players. Rows with equal scores carry
    numbers, as the format asks."""
    member = member_of(event)
    numbered = len(set(games)) < len(games)
    sheets: dict[int, ResultsSheet] = {}

    def send(players: Sequence[Player], index: int) -> object:
        key = players[0].pk
        if key not in sheets:
            rows = [
                (scores, number if numbered else None)
                for number, scores in enumerate(games, start=1)
            ]
            sheets[key] = ResultsSheet(event, member, rows)
        sheet = sheets[key]
        return attempt(lambda: sheet.send(players, index))

    return send


def _interleavings(first: Set, second: int) -> Iterator[list[tuple[int, int]]]:
    """Every order of (sender, match index). The first sender's matches go
    in every order too, once per order of their scores; the second's stay
    in theirs, as a file's rows do."""
    places = range(len(first) + second)
    orders = {
        tuple(first[index] for index in order): order
        for order in itertools.permutations(range(len(first)))
    }
    for order in orders.values():
        for chosen in itertools.combinations(places, len(first)):
            mine, theirs = iter(order), iter(range(second))
            yield [
                (0, next(mine)) if place in chosen else (1, next(theirs))
                for place in places
            ]


@pytest.fixture(params=["apps", "app_and_file"])
def senders(request: pytest.FixtureRequest) -> Callable[[Set, Set], tuple[Send, Send]]:
    def make(first: Set, second: Set) -> tuple[Send, Send]:
        event = an_event()
        if request.param == "apps":
            return _app(direct_sender(), first), _app(event_sender(event), second)
        return _app(direct_sender(), first), _file(event, second)

    return make


def _after_each(
    senders: tuple[Send, Send], first: Set, second: int, limit: int
) -> Iterator[tuple[list[tuple[int, int]], list[Player]]]:
    for order in _interleavings(first, second):
        players = four_players()
        for sender, index in order:
            senders[sender](players, index)
            assert counted(players) <= limit, order
        yield order, players


@pytest.mark.parametrize(
    "games", [(S1, S2), (S1, S1), (S1, S2, S3), (S1, S1, S1)], ids=str
)
def test_the_same_matches_from_both_all_count_once(
    senders: Callable[[Set, Set], tuple[Send, Send]], games: Set
) -> None:
    size = len(games)

    for order, players in _after_each(senders(games, games), games, size, size):
        assert (counted(players), live(players)) == (size, size), order
        assert open_holds(players) == 0, order


def test_a_mix_of_equal_and_other_scores_never_counts_twice(
    senders: Callable[[Set, Set], tuple[Send, Send]],
) -> None:
    """One match may stay held in some orders (accepted, ADR 0148)."""
    games = (S1, S1, S2)

    for order, players in _after_each(senders(games, games), games, 3, 3):
        assert live(players) == 3, order


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ((S1,), (S1, S2)),
        ((S1, S2), (S1,)),
        ((S1, S1), (S1,)),
        ((S1,), (S1, S1)),
        ((S1, S1), (S1, S2)),
        ((S1, S2), (S1, S1)),
        ((S1, S2), (S1, S3)),
        ((S1, S2, S3), (S1, S2)),
        ((S1, S1, S2), (S2, S3)),
        ((S1, S2), (S1, S1, S3)),
    ],
    ids=str,
)
def test_other_sets_never_count_more_than_one_sender_reported(
    senders: Callable[[Set, Set], tuple[Send, Send]], first: Set, second: Set
) -> None:
    limit = max(len(first), len(second))
    pair = senders(first, second)

    for _ in _after_each(pair, first, len(second), limit):
        pass


def test_refusals_sent_again_never_add_a_match(
    senders: Callable[[Set, Set], tuple[Send, Send]],
) -> None:
    """A sender that repeats its refused matches adds no word of its own."""
    first, second = (S1, S1), (S1, S2)
    pair = senders(first, second)

    for order, players in _after_each(pair, first, 2, 2):
        for _ in range(2):
            pair[1](players, 0)
            assert counted(players) <= 2, order


def test_three_senders_never_count_more_than_one_reported() -> None:
    """Each pair of scores has one sender's word, and nobody's covers all
    three."""
    sets: tuple[Set, ...] = ((S1, S2), (S2, S3), (S3, S1))
    senders = [_app(direct_sender(), games) for games in sets]
    steps = [(sender, index) for sender in range(3) for index in range(2)]
    # The senders and scores are symmetric, so one sender goes first. Every
    # third order keeps the test short.
    orders = [order for order in itertools.permutations(steps) if order[0] == (0, 0)]
    for order in orders[::3]:
        players = four_players()
        for sender, index in order:
            senders[sender](players, index)
            assert counted(players) <= 2, order
