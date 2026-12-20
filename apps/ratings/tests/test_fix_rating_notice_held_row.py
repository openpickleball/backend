"""The sender never waits for a notice a rating change holds.

A replay holds the notice rows of its players until it commits, which can
take minutes. The sender holds the player's Account while it locks the
notice, so waiting there would hang that player's account requests. It
leaves the notice for the next run instead, with no send used (#58, ADR
0145). Made-up data only.
"""

import threading
from collections.abc import Callable
from dataclasses import asdict
from datetime import date

import pytest
from django.core import mail
from django.core.cache import cache
from django.db import connection, transaction
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.emails import budget
from apps.ratings import notices
from apps.ratings.models import RatingNotice, RatingState
from apps.ratings.tests.factories import make_history, make_state, state_values
from apps.ratings.tests.notices import verified_player

DAY = date(2026, 12, 10)
WAIT_SECONDS = 20
# Far longer than a run over one player, far shorter than WAIT_SECONDS.
AT_ONCE_SECONDS = 5


@pytest.mark.django_db(transaction=True)
def test_a_notice_a_rating_change_holds_is_left_for_the_next_run(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.RATING_CHANGE_EMAILS_ENABLED = True
    monkeypatch.setattr(budget, "_today", lambda: DAY)
    monkeypatch.setattr(notices, "_today", lambda: DAY)
    player = verified_player()
    make_history(player, rating=3.42, matches_played=1)
    second = make_history(player, rating=3.51, matches_played=2)
    state = make_state(player, rating=3.51, matches_played=2)
    before = RatingState(player=player, **state_values(rating=3.42, matches_played=1))
    notices.note_rating_change(second, before, state)
    held, go = threading.Event(), threading.Event()
    results: list[notices.RatingNoticeRun] = []
    errors: list[BaseException] = []

    def run(work: Callable[[], object]) -> None:
        try:
            work()
        except BaseException as error:
            errors.append(error)
        finally:
            connection.close()

    def change() -> None:
        with transaction.atomic():
            previous = RatingState(
                player=player, **state_values(rating=3.51, matches_played=2)
            )
            third = make_history(player, rating=3.6, matches_played=3)
            state.rating, state.matches_played = 3.6, 3
            state.save()
            notices.note_rating_change(third, previous, state)
            held.set()
            assert go.wait(timeout=WAIT_SECONDS)

    def send() -> None:
        results.append(notices.send_rating_notices())

    changing = threading.Thread(target=run, args=(change,))
    sending = threading.Thread(target=run, args=(send,))
    changing.start()
    try:
        assert held.wait(timeout=WAIT_SECONDS)
        sending.start()
        sending.join(timeout=AT_ONCE_SECONDS)
        assert not sending.is_alive(), "The sender waits for the rating change."

        # The change is still open, and the Account is free again.
        with transaction.atomic():
            User.objects.select_for_update(nowait=True).get(pk=player.account_id)
        assert [asdict(result) for result in results] == [
            {"sent": 0, "dropped": 0, "deferred": 0, "busy": 1, "failed": 0}
        ]
        assert mail.outbox == []
        assert not cache.get(budget.counter_key(DAY))
        notice = RatingNotice.objects.get(player=player)
        assert notice.doubles_since == second
        assert notice.sent_on is None
    finally:
        go.set()
        changing.join(timeout=WAIT_SECONDS * 2)
        if sending.ident is not None:
            sending.join(timeout=WAIT_SECONDS * 2)

    assert errors == []
    # The next run has the change that held it, too.
    assert notices.send_rating_notices().sent == 1
    [message] = mail.outbox
    assert "3.42 to 3.60" in message.body
