"""An Event deleted while a results file is previewed (#760).

The preview takes no lock, so another request can delete the Event after the
preview checked it. The answer is then the one for a missing Event, never a
server error. Made-up data only.
"""

from threading import Thread
from typing import Any
from unittest import mock

import pytest
from django.db import connection

from apps.audit.models import AuditEvent
from apps.events.models import Event
from apps.matches import results_files
from apps.matches.permissions import MatchPermissionDenied, can_create_match
from apps.matches.results_files import preview_results_file
from apps.matches.tests.repeat_builders import S1, an_event, four_players, member_of
from apps.matches.tests.results_preview_builders import a_row, csv_file

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def _no_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    # The audit table refuses the teardown's flush once it has a row.
    monkeypatch.setattr(AuditEvent, "save", lambda self, **kwargs: None)


def test_an_event_deleted_after_the_checks_is_not_found() -> None:
    event = an_event()
    member = member_of(event)
    content = csv_file([a_row(four_players(), S1)])

    def delete() -> None:
        try:
            Event.objects.filter(pk=event.pk).delete()
        finally:
            connection.close()

    def then_deleted(*args: Any, **kwargs: Any) -> bool:
        allowed = can_create_match(*args, **kwargs)
        other = Thread(target=delete)
        other.start()
        other.join()
        return allowed

    with (
        mock.patch.object(results_files, "can_create_match", then_deleted),
        pytest.raises(MatchPermissionDenied),
    ):
        preview_results_file(
            account=member, event=event, content=content, game_target=11, location=""
        )

    assert not Event.objects.filter(pk=event.pk).exists()
