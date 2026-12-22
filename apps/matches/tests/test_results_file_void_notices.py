"""The players hear once about an Organizer's void of an upload (#761).

When the run finishes, ``send_bulk_void_notices`` stores one digest entry
and one notification per match for each player, and sends one push for
them all, so the player gets one email for the whole file. Nothing goes
out before that, for a match the run did not void, or a second time.
Made-up data only.
"""

import logging
from collections import Counter
from collections.abc import Callable, Iterator
from itertools import count
from typing import Any
from unittest import mock

import pytest
from django.core import mail
from kombu.exceptions import OperationalError

from apps.accounts.models import User
from apps.events.models import Event
from apps.matches import notices, tasks, workflow
from apps.matches.models import NoticeDigestEntry, NoticeKind
from apps.matches.tests.digest import run_digests
from apps.matches.tests.results_file_builders import moderator, organizer_member
from apps.matches.tests.results_file_void_builders import (
    REASON,
    matches_of,
    start,
    uploaded,
)
from apps.matches.tests.void_dispute_builders import member_of
from apps.matches.workflow import dispute_match, run_bulk_void, void_submission_batch
from apps.notifications import tasks as notification_tasks
from apps.notifications.models import Notification, NotificationKind
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = [pytest.mark.django_db, pytest.mark.digest_waits]

Capture = Callable[..., Any]


@pytest.fixture
def pushes() -> Iterator[mock.MagicMock]:
    with mock.patch.object(notification_tasks.send_push, "delay") as patched:
        yield patched


@pytest.fixture
def owned() -> tuple[Event, User]:
    return organizer_member()


@pytest.fixture
def players() -> list[Player]:
    """One player against three others: three matches."""
    busy, *others = [PlayerFactory.create() for _ in range(4)]
    return [player for other in others for player in (busy, other)]


def _entries(player: Player) -> list[int]:
    return list(
        NoticeDigestEntry.objects.filter(
            account=player.account, kind=NoticeKind.MATCH_VOIDED
        )
        .order_by("pk")
        .values_list("match_id", flat=True)
    )


def _notified(player: Player) -> list[int]:
    return sorted(
        Notification.objects.filter(
            account=player.account, kind=NotificationKind.MATCH_VOIDED
        ).values_list("match_id", flat=True)
    )


def test_a_player_in_three_matches_gets_one_email_and_one_push(
    owned: tuple[Event, User],
    players: list[Player],
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    event, member = owned
    results_file = uploaded(member, event, players)
    run = start(results_file, member)
    ids = [match.pk for match in matches_of(results_file)]

    with django_capture_on_commit_callbacks(execute=True):
        run_bulk_void(run.pk)

    busy = players[0]
    assert _entries(busy) == ids
    assert _notified(busy) == ids
    assert _entries(players[1]) == ids[:1]
    [push] = pushes.call_args_list
    assert len(push.args[0]) == 6
    run_digests()
    emailed = Counter(message.to[0] for message in mail.outbox)
    assert emailed == Counter({player.account.email: 1 for player in set(players)})
    [message] = [m for m in mail.outbox if m.to == [busy.account.email]]
    for match in matches_of(results_file):
        assert match.public_code in str(message.body)


def test_nothing_goes_out_before_the_run_finishes_or_a_second_time(
    owned: tuple[Event, User],
    players: list[Player],
    pushes: mock.MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    event, member = owned
    results_file = uploaded(member, event, players)
    run = start(results_file, member)
    readings = count()
    monkeypatch.setattr(
        workflow, "monotonic", lambda: 0.0 if next(readings) < 2 else 1e12
    )

    with django_capture_on_commit_callbacks(execute=True):
        assert run_bulk_void(run.pk, deadline=1.0) is None
    assert not NoticeDigestEntry.objects.exists()
    assert not Notification.objects.exists()

    monkeypatch.undo()
    with mock.patch.object(notification_tasks.send_push, "delay") as later:
        with django_capture_on_commit_callbacks(execute=True):
            assert run_bulk_void(run.pk) is not None
        assert later.call_count == 1
        run_digests()
        mail.outbox.clear()
        with django_capture_on_commit_callbacks(execute=True):
            run_bulk_void(run.pk)
            run_bulk_void(start(results_file, member).pk)
        assert later.call_count == 1

    assert not NoticeDigestEntry.objects.exists()
    assert Notification.objects.count() == 6
    assert mail.outbox == []


def test_a_match_the_run_did_not_void_is_in_no_notice(
    owned: tuple[Event, User],
    players: list[Player],
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    event, uploader = owned
    playing = member_of(event, players[1].account)
    results_file = uploaded(uploader, event, players)
    refused, *voided = matches_of(results_file)
    dispute_match(refused, actor=players[0].account)
    run = start(results_file, playing)

    with django_capture_on_commit_callbacks(execute=True):
        run_bulk_void(run.pk)

    assert _entries(players[0]) == [match.pk for match in voided]
    assert _entries(players[1]) == []


def test_an_inactive_player_gets_nothing(
    owned: tuple[Event, User],
    players: list[Player],
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    event, member = owned
    results_file = uploaded(member, event, players)
    User.objects.filter(pk=players[1].account_id).update(is_active=False)

    with django_capture_on_commit_callbacks(execute=True):
        run_bulk_void(start(results_file, member).pk)

    assert _entries(players[1]) == []
    assert _notified(players[1]) == []
    assert len(_entries(players[0])) == 3


def test_a_moderators_run_and_an_empty_run_tell_nobody(
    owned: tuple[Event, User],
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    event, member = owned
    results_file = uploaded(member, event, players)

    with (
        mock.patch.object(tasks.send_bulk_void_notices, "delay") as delay,
        django_capture_on_commit_callbacks(execute=True),
    ):
        void_submission_batch(
            results_file.submission_batch, actor=moderator(), reason=REASON
        )
        run_bulk_void(start(results_file, member).pk)

    delay.assert_not_called()


def test_the_task_gets_the_run_id_only(
    owned: tuple[Event, User],
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    event, member = owned
    run = start(uploaded(member, event, players), member)

    with (
        mock.patch.object(tasks.send_bulk_void_notices, "delay") as delay,
        django_capture_on_commit_callbacks(execute=True),
    ):
        run_bulk_void(run.pk)

    delay.assert_called_once_with(run.pk)


def test_a_broker_error_is_logged_by_run_id_and_class_only(
    owned: tuple[Event, User],
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    event, member = owned
    run = start(uploaded(member, event, players), member)

    with (
        mock.patch.object(
            tasks.send_bulk_void_notices,
            "delay",
            side_effect=OperationalError("redis://made-up-host"),
        ),
        caplog.at_level(logging.ERROR, logger=notices.__name__),
        django_capture_on_commit_callbacks(execute=True),
    ):
        run_bulk_void(run.pk)

    assert caplog.messages == [
        f"Could not queue void notices for bulk void run {run.pk} (OperationalError)."
    ]
