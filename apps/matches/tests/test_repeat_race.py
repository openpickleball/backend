"""Two submissions of one match at the same moment count once (#712,
ADR 0148), also when both say it is another match.

Two real connections send together, as ``test_direct_authority_race.py``
does. The lineup lock makes the second wait for the first, so it sees the
first one's match. The constraint on ``(fingerprint, repeat)`` refuses a
copy even from a path that skipped the lock. Made-up data only.
"""

import threading
from collections.abc import Callable, Sequence

import pytest
from django.db import IntegrityError, connection, transaction

from apps.audit.models import AuditEvent
from apps.matches.models import Match
from apps.matches.services import DuplicateMatchError
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    Games,
    ResultsSheet,
    an_event,
    counted,
    direct_sender,
    event_sender,
    four_players,
    live,
    member_of,
    open_holds,
    report,
)
from apps.matches.workflow import settle_restated
from apps.players.models import Player

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def _no_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    # The audit table refuses the teardown's flush once it has a row.
    monkeypatch.setattr(AuditEvent, "save", lambda self, **kwargs: None)


def _together(*sends: Callable[[], object]) -> list[str]:
    """Run ``sends`` at once, each on its own connection."""
    barrier = threading.Barrier(len(sends))
    outcomes: list[str] = []

    def run(send: Callable[[], object]) -> None:
        try:
            barrier.wait(timeout=15)
            send()
            outcomes.append("recorded")
        except DuplicateMatchError as error:
            settle_restated(error)
            outcomes.append("duplicate")
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(send,)) for send in sends]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return sorted(outcomes)


def test_one_app_sends_one_id_twice() -> None:
    players, app = four_players(), direct_sender()

    def send() -> Match:
        return app.send(players, S1, "made-up-same")

    assert _together(send, send) == ["duplicate", "recorded"]
    assert (counted(), live()) == (1, 1)


def test_two_apps_send_one_match() -> None:
    players, one, two = four_players(), direct_sender(), direct_sender()

    outcomes = _together(lambda: one.send(players, S1), lambda: two.send(players, S1))

    assert outcomes == ["duplicate", "recorded"]
    assert (counted(), live()) == (1, 1)


def test_two_members_send_one_file_together() -> None:
    event, players = an_event(), four_players()
    rows: Sequence[tuple[Games, int | None]] = ((S1, 1), (S1, 2))
    sheets = [ResultsSheet(event, member_of(event), rows) for _ in range(2)]

    first = _together(*(lambda sheet=sheet: sheet.send(players, 0) for sheet in sheets))
    second = _together(
        *(lambda sheet=sheet: sheet.send(players, 1) for sheet in sheets)
    )

    assert first == second == ["duplicate", "recorded"]
    assert (counted(), live()) == (2, 2)


def test_two_players_both_say_it_is_another_match() -> None:
    """The second one did not name the first one's new report."""
    players = four_players()
    first = report(players, S1)

    def again(by: int) -> Callable[[], Match]:
        return lambda: report(players, S1, by=by, separate_from=[first.public_code])

    assert _together(again(0), again(1)) == ["duplicate", "recorded"]
    assert live() == 2


def test_two_senders_answer_each_others_holds_together() -> None:
    """Each holds one match and sends the other one now."""
    event, players = an_event(), four_players()
    one, two = direct_sender(), event_sender(event)
    one.send(players, S1)
    two.send(players, S2)
    assert counted() == 0

    outcomes = _together(lambda: one.send(players, S2), lambda: two.send(players, S1))

    assert outcomes == ["duplicate", "duplicate"]
    assert (counted(), live(), open_holds()) == (2, 2, 0)


def test_the_constraint_refuses_a_copy_that_skipped_the_lock() -> None:
    """Both computed the same ``repeat``, so the second insert fails."""
    players: list[Player] = four_players()
    match = direct_sender().send(players, S1)

    match.pk, match.public_code, match.external_id = None, None, "made-up-raw"  # type: ignore[assignment]
    match._state.adding = True
    with pytest.raises(IntegrityError), transaction.atomic():
        match.save()

    assert live() == 1
