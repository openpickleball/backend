"""No dataset exists without its Audit Event (#485). Made-up data only.

The data was written before the event was committed, so a process killed
in between left a whole copy that nothing recorded. The event is committed
first now. When the write then fails, the copy is removed, the event
stays, and the command says so.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from django.core.management import CommandError, call_command
from django.db import transaction

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import MatchFormat
from apps.ratings import engine_dataset
from apps.ratings.tests.builders import saved_match

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db


@pytest.fixture
def accounts(monkeypatch: pytest.MonkeyPatch) -> "tuple[_User, _User]":
    """A recipient and an approver, with one match to export."""
    monkeypatch.setattr(engine_dataset, "MIN_LIVE_PLAYERS", 2)
    saved_match(
        match_format=MatchFormat.SINGLES,
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
    )
    recipient: _User = UserFactory.create()
    approver: _User = UserFactory.create(is_staff=True, is_superuser=True)
    return recipient, approver


def _run(accounts: "tuple[_User, _User]", output: Path) -> str:
    recipient, approver = accounts
    out = StringIO()
    call_command(
        "export_engine_dataset",
        recipient=recipient.pk,
        approved_by=approver.pk,
        output=output,
        stdout=out,
    )
    return out.getvalue()


def _events() -> int:
    return AuditEvent.objects.filter(action=AuditAction.ENGINE_DATASET_EXPORT).count()


def test_no_data_is_in_the_file_until_the_event_is_committed(
    accounts: "tuple[_User, _User]",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = tmp_path / "dataset.json"
    atomic = transaction.atomic
    at_commit: list[tuple[int, int]] = []

    @contextmanager
    def looked_at(**kwargs: Any) -> Iterator[None]:
        with atomic():
            yield
            at_commit.append((output.stat().st_size, _events()))

    with monkeypatch.context() as patch:
        patch.setattr(transaction, "atomic", looked_at)
        _run(accounts, output)

    # The last block to end is the export's own: an empty file, one event.
    assert at_commit[-1] == (0, 1)
    assert output.stat().st_size > 0
    assert _events() == 1


def test_a_write_that_fails_after_the_commit_keeps_the_event_and_no_file(
    accounts: "tuple[_User, _User]",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(descriptor: int) -> None:
        raise OSError("made-up-detail")

    monkeypatch.setattr("os.fsync", fail)

    with pytest.raises(CommandError) as caught:
        _run(accounts, tmp_path / "dataset.json")

    assert str(caught.value) == (
        "The export was recorded, but no copy was made (OSError). "
        "Run it again for a new one."
    )
    assert list(tmp_path.iterdir()) == []
    assert _events() == 1
