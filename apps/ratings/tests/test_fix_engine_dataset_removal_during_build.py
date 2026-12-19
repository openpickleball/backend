"""A removal that commits during a dataset build (#485). Made-up data only.

The build reads the matches, then two more things. An ordinary Account
deletion that committed between those two left the player in the file as a
live one, with one code across all their matches. Each test here removes a
player before one of the two reads, whatever their order.
"""

from collections.abc import Callable

import pytest

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import MatchFormat, Team
from apps.players.models import Player
from apps.players.underage import remove_underage_player
from apps.ratings import engine_dataset
from apps.ratings.engine_dataset import build_engine_dataset
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db


def _delete(player: Player) -> None:
    delete_account(player.account, actor=player.account)


def _remove_underage(player: Player) -> None:
    moderator = UserFactory.create(is_staff=True, is_superuser=True)
    remove_underage_player(player, moderator=moderator)


def _before_read(
    monkeypatch: pytest.MonkeyPatch, number: int, change: Callable[[], None]
) -> list[str]:
    """Run ``change`` just before read ``number`` of the two that follow the
    matches. Returns the reads that ran, in order."""
    ran: list[str] = []

    def hook(name: str) -> None:
        original: Callable[[], set[int]] = getattr(engine_dataset, name)

        def read() -> set[int]:
            ran.append(name)
            if len(ran) == number:
                change()
            return original()

        monkeypatch.setattr(engine_dataset, name, read)

    hook("_accepted_accounts")
    hook("_underage_accounts")
    return ran


@pytest.mark.parametrize("number", [1, 2])
@pytest.mark.parametrize("remove", [_delete, _remove_underage])
def test_a_removal_before_the_last_read_leaves_the_match_out(
    remove: Callable[[Player], None], number: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, players = saved_match(
        match_format=MatchFormat.SINGLES,
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
    )
    assert len(build_engine_dataset().matches) == 1
    ran = _before_read(monkeypatch, number, lambda: remove(players[Team.A][0]))

    dataset = build_engine_dataset()

    assert len(ran) == 2
    assert dataset.matches == ()
    assert dataset.counts.left_out == 1
