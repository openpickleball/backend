"""The ``export_engine_dataset`` command (#485). Made-up data only.

Who may run it, what it refuses, the file it writes, and its one Audit
Event. ``test_engine_dataset`` covers what a copy holds.
"""

import json
import logging
import os
import re
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import OperationalError, transaction
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import MatchFormat, Team
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings import engine_dataset
from apps.ratings.tests.builders import saved_match

if TYPE_CHECKING:
    from django.contrib.auth.models import _User
    from pytest_django.fixtures import Settings

pytestmark = pytest.mark.django_db


def _singles(a: Player, b: Player) -> None:
    saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [a], Team.B: [b]},
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
    )


@pytest.fixture
def ledger(monkeypatch: pytest.MonkeyPatch) -> list[Player]:
    """Two matches between four players, enough while the minimum is 4."""
    monkeypatch.setattr(engine_dataset, "MIN_LIVE_PLAYERS", 4)
    players: list[Player] = [PlayerFactory.create() for _ in range(4)]
    _singles(players[0], players[1])
    _singles(players[2], players[3])
    return players


@pytest.fixture
def recipient() -> "_User":
    account: _User = UserFactory.create()
    return account


@pytest.fixture
def approver() -> "_User":
    account: _User = UserFactory.create(is_staff=True, is_superuser=True)
    return account


def _run(recipient: object, approver: object, output: Path, **options: Any) -> str:
    out = StringIO()
    call_command(
        "export_engine_dataset",
        "--recipient",
        str(getattr(recipient, "pk", recipient)),
        "--approved-by",
        str(getattr(approver, "pk", approver)),
        "--output",
        str(output),
        stdout=out,
        **options,
    )
    return out.getvalue()


def _events() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=AuditAction.ENGINE_DATASET_EXPORT))


def test_it_writes_one_private_file_and_prints_counts_only(
    ledger: list[Player],
    recipient: "_User",
    approver: "_User",
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    output = tmp_path / "dataset.json"

    with caplog.at_level(logging.DEBUG):
        printed = _run(recipient, approver, output, verbosity=3)

    data = json.loads(output.read_text())
    assert len(data["matches"]) == 2
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert list(tmp_path.iterdir()) == [output]
    assert printed.splitlines() == [
        "Matches exported: 2",
        "Players in them, deleted Accounts not counted: 4",
        "Counted matches left out: 0",
    ]
    assert [r for r in caplog.records if r.name.startswith("apps.ratings")] == []


def test_the_audit_event_names_the_approver_the_recipient_and_the_deadline(
    ledger: list[Player],
    recipient: "_User",
    approver: "_User",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        timezone, "now", lambda: datetime(2026, 12, 19, 23, 30, tzinfo=UTC)
    )
    output = tmp_path / "dataset.json"

    _run(recipient, approver, output)

    [event] = _events()
    assert event.actor_user_id == approver.pk
    assert event.target == recipient
    assert event.before is None
    assert event.after == {
        "export_id": json.loads(output.read_text())["export_id"],
        "matches": 2,
        "delete_by": "2027-03-19",
    }
    assert event.reason == ""


def _turn_off(account: "_User") -> None:
    account.is_active = False
    account.save(update_fields=["is_active"])


@pytest.mark.parametrize(
    ("setting", "version"),
    [("TERMS_OF_SERVICE_VERSION", 4), ("PRIVACY_POLICY_VERSION", 14)],
)
def test_it_refuses_while_the_agreements_do_not_state_the_purpose(
    setting: str,
    version: int,
    ledger: list[Player],
    recipient: "_User",
    approver: "_User",
    tmp_path: Path,
    settings: "Settings",
) -> None:
    setattr(settings, setting, version)

    _assert_refused(recipient, approver, tmp_path / "dataset.json", "Privacy Policy")


def _assert_refused(
    recipient: object, approver: object, output: Path, words: str
) -> None:
    with pytest.raises(CommandError, match=words):
        _run(recipient, approver, output)
    assert _events() == []
    assert not output.exists()


@pytest.mark.parametrize(
    "change",
    [
        lambda account: setattr(account, "is_superuser", False),
        lambda account: setattr(account, "is_active", False),
    ],
)
def test_it_refuses_an_approver_who_is_not_an_active_superuser(
    change: "Callable[[_User], None]",
    ledger: list[Player],
    recipient: "_User",
    approver: "_User",
    tmp_path: Path,
) -> None:
    change(approver)
    approver.save()

    _assert_refused(recipient, approver, tmp_path / "dataset.json", "superuser")


def test_it_refuses_an_approver_or_recipient_that_does_not_exist(
    ledger: list[Player], recipient: "_User", approver: "_User", tmp_path: Path
) -> None:
    output = tmp_path / "dataset.json"

    _assert_refused(recipient, 0, output, "superuser")
    _assert_refused(0, approver, output, "recipient")


def test_it_refuses_a_recipient_whose_account_is_not_active(
    ledger: list[Player], recipient: "_User", approver: "_User", tmp_path: Path
) -> None:
    _turn_off(recipient)
    _assert_refused(recipient, approver, tmp_path / "dataset.json", "recipient")


def test_it_refuses_a_recipient_whose_account_was_deleted(
    ledger: list[Player], approver: "_User", tmp_path: Path
) -> None:
    player = ledger[0]
    delete_account(player.account, actor=player.account)

    _assert_refused(player.account_id, approver, tmp_path / "dataset.json", "recipient")


def test_it_refuses_a_path_that_exists(
    ledger: list[Player], recipient: "_User", approver: "_User", tmp_path: Path
) -> None:
    taken = tmp_path / "taken.json"
    taken.write_text("keep me")
    link = tmp_path / "link.json"
    link.symlink_to(tmp_path / "nowhere.json")

    for output in (taken, link, tmp_path):
        with pytest.raises(CommandError, match="exists"):
            _run(recipient, approver, output)

    assert taken.read_text() == "keep me"
    assert link.is_symlink()
    assert not (tmp_path / "nowhere.json").exists()
    assert _events() == []


def test_it_refuses_a_path_whose_directory_does_not_exist(
    ledger: list[Player], recipient: "_User", approver: "_User", tmp_path: Path
) -> None:
    (tmp_path / "file").write_text("")

    for parent in ("missing", "file"):
        with pytest.raises(CommandError, match="directory"):
            _run(recipient, approver, tmp_path / parent / "dataset.json")

    assert not (tmp_path / "missing").exists()
    assert _events() == []


def test_it_refuses_a_path_inside_the_repository(
    ledger: list[Player], recipient: "_User", approver: "_User", tmp_path: Path
) -> None:
    root = Path(settings.BASE_DIR)
    link = tmp_path / "link"
    link.symlink_to(root / "apps", target_is_directory=True)
    outputs = (
        root / "dataset-485.json",
        root / "apps" / "dataset-485.json",
        tmp_path / ".." / tmp_path.name / "link" / "dataset-485.json",
        Path(os.path.relpath(root / "dataset-485.json")),
    )

    for output in outputs:
        _assert_refused(recipient, approver, output, "repository")


def test_every_refusal_but_the_small_dataset_comes_before_the_build(
    recipient: "_User",
    approver: "_User",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse() -> None:
        raise AssertionError("The ledger was read.")

    monkeypatch.setattr(engine_dataset, "build_engine_dataset", refuse)

    _assert_refused(recipient, recipient, tmp_path / "a.json", "superuser")
    _assert_refused(0, approver, tmp_path / "a.json", "recipient")
    _assert_refused(recipient, approver, tmp_path / "no" / "a.json", "directory")


def test_it_refuses_fewer_than_50_live_players(
    recipient: "_User", approver: "_User", tmp_path: Path
) -> None:
    players = [PlayerFactory.create() for _ in range(51)]
    for first, second in zip(players[0:48:2], players[1:49:2], strict=True):
        _singles(first, second)
    # 49 live players, and one whose Account is deleted, who does not count.
    _singles(players[48], players[49])
    delete_account(players[49].account, actor=players[49].account)

    _assert_refused(recipient, approver, tmp_path / "a.json", "50")

    _singles(players[48], players[50])
    _run(recipient, approver, tmp_path / "a.json")

    assert len(json.loads((tmp_path / "a.json").read_text())["matches"]) == 26
    assert len(_events()) == 1


def test_a_failed_event_leaves_no_file(
    ledger: list[Player],
    recipient: "_User",
    approver: "_User",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(**kwargs: object) -> None:
        raise RuntimeError("made-up-detail")

    monkeypatch.setattr(engine_dataset, "record_event", fail)

    _assert_fails_unprinted(recipient, approver, tmp_path, "RuntimeError")


def _assert_fails_unprinted(
    recipient: "_User", approver: "_User", directory: Path, name: str
) -> None:
    """The command fails naming only the error's class, and keeps nothing."""
    with pytest.raises(CommandError) as caught:
        _run(recipient, approver, directory / "dataset.json")
    assert str(caught.value) == (
        f"The export failed ({name}). Check that no file is left at the output path."
    )
    assert list(directory.iterdir()) == []
    assert _events() == []


def test_a_failed_write_leaves_no_file_and_no_event(
    ledger: list[Player],
    recipient: "_User",
    approver: "_User",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(descriptor: int) -> None:
        raise OSError("made-up-detail")

    monkeypatch.setattr(os, "fsync", fail)

    _assert_fails_unprinted(recipient, approver, tmp_path, "OSError")


def test_a_failed_commit_leaves_no_file(
    ledger: list[Player],
    recipient: "_User",
    approver: "_User",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    atomic = transaction.atomic
    written: list[bool] = []

    @contextmanager
    def commit_fails(**kwargs: Any) -> Iterator[None]:
        with atomic():
            yield
            written.append((tmp_path / "dataset.json").exists())
            raise OperationalError("made-up-detail")

    # Undone before the events are read below.
    with monkeypatch.context() as patch:
        patch.setattr(transaction, "atomic", commit_fails)
        with pytest.raises(CommandError, match=r"^The export failed"):
            _run(recipient, approver, tmp_path / "dataset.json")

    assert written == [True]
    assert list(tmp_path.iterdir()) == []
    assert _events() == []


def test_a_file_that_appears_during_the_export_is_kept(
    ledger: list[Player],
    recipient: "_User",
    approver: "_User",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = tmp_path / "dataset.json"
    build = engine_dataset.build_engine_dataset

    def build_while_another_writes() -> engine_dataset.EngineDataset:
        output.write_text("keep me")
        return build()

    monkeypatch.setattr(
        engine_dataset, "build_engine_dataset", build_while_another_writes
    )

    with pytest.raises(CommandError, match="exists"):
        _run(recipient, approver, output)

    assert output.read_text() == "keep me"
    assert _events() == []


def test_nothing_printed_names_a_date_or_the_file(
    ledger: list[Player], recipient: "_User", approver: "_User", tmp_path: Path
) -> None:
    printed = _run(recipient, approver, tmp_path / "dataset.json")

    assert re.search(r"\d{4}-\d{2}|[0-9a-f]{8}|json", printed) is None
