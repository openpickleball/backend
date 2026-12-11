"""A member may upload a match they played in (#585).

Organizers are vetted, so the CSV upload does not apply the own-player
rule of the single-match operations (#566): a row with the uploader's
own Player on either team is recorded like any other row, confirmed
outside the Organizer's trial. Made-up data only.
"""

from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest

from apps.matches import tasks
from apps.matches.models import Match, MatchStatus, ResultsFile
from apps.matches.results_files import process_results_file
from apps.matches.tests.results_file_builders import organizer_member, row, upload
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def no_results_file_queue() -> Iterator[Any]:
    # These tests call processing directly.
    with mock.patch.object(tasks.process_results_file, "delay") as patched:
        yield patched


def test_rows_with_the_uploaders_own_player_are_recorded() -> None:
    event, member = organizer_member()
    own: Player = PlayerFactory.create(account=member)
    a, b = PlayerFactory.create(), PlayerFactory.create()
    results_file = upload(member, event, [row(own, a, 7), row(b, own, 5)])

    process_results_file(results_file.pk)

    stored = ResultsFile.objects.get(pk=results_file.pk)
    assert [result["result"] for result in stored.report] == ["recorded", "recorded"]
    assert all(result["issues"] == [] for result in stored.report)
    matches = Match.objects.filter(submission_batch=stored.submission_batch)
    assert matches.count() == 2
    assert matches.filter(participants__player=own).count() == 2
    assert {match.status for match in matches} == {MatchStatus.CONFIRMED}
