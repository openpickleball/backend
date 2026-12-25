"""One recipient's failed notice does not drop the others (#272, F5).

A failure storing one recipient's notice for the digest (#37) is logged
with the match's row id and the error class only, and the other
recipients and matches still get theirs. Made-up data only.
"""

import logging
from collections.abc import Callable
from typing import Any

import pytest
from django.core import mail

from apps.matches import notices
from apps.matches.models import Match, MatchFormat
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.workflow import dispute_match
from apps.players.models import Player

pytestmark = pytest.mark.django_db

SECRET = "made-up secret text"
Capture = Callable[..., Any]


def _failing_for(account_pk: int) -> Callable[[Any], bool]:
    real = notices._store

    def store(notice: Any) -> bool:
        if notice.account.pk == account_pk:
            raise RuntimeError(SECRET)
        return real(notice)

    return store


def _notice_logs(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == notices.__name__]


def test_one_failed_dispute_notice_does_not_drop_the_other(
    players: list[Player],
    confirmed: Match,
    django_capture_on_commit_callbacks: Capture,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(notices, "_store", _failing_for(players[2].account.pk))

    with (
        caplog.at_level(logging.WARNING, logger=notices.__name__),
        django_capture_on_commit_callbacks(execute=True),
    ):
        dispute_match(confirmed, actor=players[0].account)

    assert [m.to for m in mail.outbox] == [[players[3].account.email]]
    assert _notice_logs(caplog) == [
        f"Could not queue notices for match {confirmed.pk} (RuntimeError)."
    ]
    assert SECRET not in caplog.text


def test_one_failed_hold_notice_does_not_drop_the_others(
    players: list[Player],
    confirmed: Match,
    django_capture_on_commit_callbacks: Capture,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(notices, "_store", _failing_for(players[0].account.pk))

    with (
        caplog.at_level(logging.WARNING, logger=notices.__name__),
        django_capture_on_commit_callbacks(execute=True),
    ):
        newer = record_match(
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=((11, 2), (11, 3)),
            played_on=WORKFLOW_PLAYED_ON,
            submitted_by_user=players[1].account,
        ).match

    # Three other players, one digest each listing both held matches.
    assert len(mail.outbox) == 3
    assert players[0].account.email not in {m.to[0] for m in mail.outbox}
    for held in (newer, confirmed):
        assert sum(str(held.public_code) in str(m.body) for m in mail.outbox) == 3
    assert sorted(_notice_logs(caplog)) == sorted(
        f"Could not queue notices for match {held.pk} (RuntimeError)."
        for held in (newer, confirmed)
    )
    assert SECRET not in caplog.text
