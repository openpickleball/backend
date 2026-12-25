"""A replaced void is told when no recorded email will tell it (#303).

The digest drops a void notice when the match that replaced the voided one
tells the player, as a recorded match. It looked only at the player's
recorded match email setting when the digest ran. A player who had it off
when the new match was recorded, and on again before the digest, heard of
neither. So did one whose setting changed between the digest's checks of
their two entries. Made-up data only.
"""

from collections.abc import Callable
from typing import Any

import pytest
from django.core import mail

from apps.accounts.models import User
from apps.events.models import Event
from apps.matches import digest
from apps.matches.models import Match, NoticeDigestEntry, NoticeKind
from apps.matches.tests.digest import run_digests
from apps.matches.tests.void_dispute_builders import (
    REASON,
    event_match,
    member_of,
    organizer_void,
)
from apps.matches.workflow import dispute_void, restore_voided_match
from apps.players.models import Player

pytestmark = [pytest.mark.django_db, pytest.mark.digest_waits]

Capture = Callable[..., Any]
RECORDED = "A match you played in was recorded on OPEN"
VOIDED = "A match you played in was voided on OPEN"


def _set(player: Player, *, on: bool) -> None:
    Player.objects.filter(pk=player.pk).update(recorded_match_emails=on)


def _to(player: Player) -> list[Any]:
    return [m for m in mail.outbox if m.to == [player.account.email]]


def _void_and_restore(match: Match, member: User, other: Player) -> Match:
    organizer_void(match, member)
    dispute_void(match, actor=other.account)
    return restore_voided_match(match, actor=member, reason=REASON)


def test_the_void_is_told_when_the_setting_is_back_on(
    event: Event,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    member = member_of(event)
    match = event_match(event, players, member)
    _set(players[0], on=False)
    with django_capture_on_commit_callbacks(execute=True):
        _void_and_restore(match, member, players[1])
    _set(players[0], on=True)

    run_digests()

    [message] = _to(players[0])
    assert message.subject == VOIDED
    assert match.public_code in message.body
    # On throughout, the new match's recorded notice tells it, alone.
    assert [m.subject for m in _to(players[2])] == [RECORDED]
    assert not NoticeDigestEntry.objects.exists()


def test_a_change_between_two_checks_never_drops_both(
    event: Event,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    member = member_of(event)
    match = event_match(event, players, member)
    with django_capture_on_commit_callbacks(execute=True):
        new = _void_and_restore(match, member, players[1])
    still_true = digest._still_true

    def check_then_turn_off(entry: NoticeDigestEntry, account: User) -> bool:
        holds = still_true(entry, account)
        if entry.kind == NoticeKind.MATCH_VOIDED:
            _set(players[0], on=False)
        return holds

    monkeypatch.setattr(digest, "_still_true", check_then_turn_off)

    run_digests()

    [message] = _to(players[0])
    assert message.subject == RECORDED
    assert new.public_code in message.body
