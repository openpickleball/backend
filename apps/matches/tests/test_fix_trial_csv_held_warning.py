"""A pending trial row held as a possible duplicate gets the warning (#371).

``docs/csv-format.md`` promises a ``possible_duplicate`` warning on a
recorded row held from counting. During the trial the rows are pending,
so the warning must follow the hold, not the status. Made-up data only.
"""

from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches import tasks
from apps.matches.models import ResultsFile
from apps.matches.results_files import process_results_file
from apps.matches.tests.results_file_builders import another_senders_match, row, upload
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def no_queue() -> Iterator[Any]:
    with mock.patch.object(tasks.process_results_file, "delay") as patched:
        yield patched


def test_both_pending_held_trial_rows_get_the_warning() -> None:
    event = EventFactory.create(organizer=verified_organizer(trial=True))
    member = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=member)
    a, b = PlayerFactory.create(), PlayerFactory.create()
    another_senders_match(a, b)
    results_file = upload(member, event, [row(a, b, 7), row(a, b, 5)])
    process_results_file(results_file.pk)
    first, second = ResultsFile.objects.get(pk=results_file.pk).report
    assert first["result"] == second["result"] == "recorded"
    for stored in (first, second):
        assert [w["code"] for w in stored["warnings"]] == ["possible_duplicate"]
