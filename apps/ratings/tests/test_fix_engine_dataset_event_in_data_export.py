"""A recipient's data export names the dataset they got (#485).

Made-up data only. The Audit Event held the export's id as ``export_id``.
A data export drops every key that ends in ``_id``, since those hold row
ids, so the recipient could not tell which copy to delete.
"""

import json
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command

from apps.accounts.tests.factories import UserFactory
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.exports.builder import build_export
from apps.matches.models import MatchFormat
from apps.ratings import engine_dataset
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db


def test_the_recipients_data_export_names_the_dataset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine_dataset, "MIN_LIVE_PLAYERS", 2)
    saved_match(
        match_format=MatchFormat.SINGLES,
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
    )
    recipient = UserFactory.create()
    approver = UserFactory.create(is_staff=True, is_superuser=True)
    output = tmp_path / "dataset.json"
    call_command(
        "export_engine_dataset",
        recipient=recipient.pk,
        approved_by=approver.pk,
        output=output,
        stdout=StringIO(),
    )

    events = build_export(recipient).audit_events

    [after] = [e.after for e in events if e.action == "engine_dataset.export"]
    assert isinstance(after, dict)
    assert after["export"] == json.loads(output.read_text())["export_id"]
    assert set(after) == {"export", "matches", "delete_by"}
