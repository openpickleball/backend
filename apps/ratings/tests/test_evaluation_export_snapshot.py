"""The evaluation export reads one snapshot (#789). Made-up data only.

Real transactions, with the Audit Event switched off, so no audit row is
left for the teardown's flush.
"""

import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from django.db import connection

from apps.accounts.models import AgreementAcceptance
from apps.accounts.tests.factories import UserFactory
from apps.events.tests.factories import EventFactory
from apps.ratings import evaluation_export
from apps.ratings.evaluation_export import export_evaluation_data
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db(transaction=True)

KEY = "ab" * 32


def _in_another_session(work: Any) -> None:
    def run() -> None:
        try:
            work()
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(timeout=30)
    assert not thread.is_alive()


def test_what_commits_during_the_export_is_not_in_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A match recorded, and every acceptance deleted, after the first query:
    the export still sees neither."""
    monkeypatch.setattr(evaluation_export, "MIN_PRIVACY_VERSION", 1)
    monkeypatch.setattr(evaluation_export, "record_event", lambda **kwargs: None)
    runner = UserFactory.create(is_staff=True, is_superuser=True)
    event = EventFactory.create()
    kept = saved_match(event=event)[0]
    levels: list[str] = []
    times: list[datetime] = []
    clock = evaluation_export._database_time

    def then_others_commit() -> datetime:
        times.append(clock())
        with connection.cursor() as cursor:
            cursor.execute("SHOW transaction_isolation")
            levels.append(cursor.fetchone()[0])

        def change() -> None:
            saved_match(event=event)
            AgreementAcceptance.objects.all().delete()

        _in_another_session(change)
        return times[0]

    monkeypatch.setattr(evaluation_export, "_database_time", then_others_commit)

    counts = export_evaluation_data(
        run_by=runner.pk,
        purpose="count",
        output_dir=tmp_path / "export",
        read_key=lambda: KEY,
    )

    assert levels == ["repeatable read"]
    assert abs(datetime.now(UTC) - times[0]) < timedelta(minutes=5)
    assert counts.matches == 1
    text = (tmp_path / "export" / "matches.csv").read_text()
    assert str(kept.public_code) in text
    assert not AgreementAcceptance.objects.exists()
