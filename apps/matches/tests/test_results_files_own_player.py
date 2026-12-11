"""A CSV row with the uploader's own Player fails (#585).

The own-player rule of ``organizer_change_refusal`` (#566) applies to
each row of an upload: a row with the uploader's Player on either team
fails with ``own_player``, naming only the ID columns that hold that
Player, and is not recorded. The other rows are recorded as before.
Made-up data only.
"""

from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest

from apps.matches import results_files, tasks
from apps.matches.models import Match, ResultsFile
from apps.matches.results_files import process_results_file
from apps.matches.tests.results_file_builders import organizer_member, row, upload
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

OWN_PLAYER_MESSAGE = (
    "Your own player is in this match. Another member of your organizer must record it."
)


@pytest.fixture(autouse=True)
def no_results_file_queue() -> Iterator[Any]:
    # These tests call processing directly.
    with mock.patch.object(tasks.process_results_file, "delay") as patched:
        yield patched


def _doubles(team_a: list[Player], team_b: list[Player]) -> list[str]:
    players: list[str] = []
    for player in (*team_a, *team_b):
        players += [player.display_name, player.public_code]
    return ["D", "SIDEOUT", "", "2026-06-01", *players, "11", "7", *[""] * 8]


def _issues(result: dict[str, Any]) -> list[tuple[list[str], str, str]]:
    return [
        (issue["columns"], issue["code"], issue["message"])
        for issue in result["issues"]
    ]


def test_rows_with_the_uploaders_player_fail_and_the_others_are_recorded() -> None:
    event, member = organizer_member()
    own: Player = PlayerFactory.create(account=member)
    a, b, c, d, e = (PlayerFactory.create() for _ in range(5))
    results_file = upload(
        member,
        event,
        [row(own, a, 7), row(b, c, 5), _doubles([a, b], [d, own]), row(e, d, 9)],
    )

    process_results_file(results_file.pk)

    stored = ResultsFile.objects.get(pk=results_file.pk)
    first, second, third, fourth = stored.report
    assert first["result"] == "failed"
    assert _issues(first) == [(["playerA1Id"], "own_player", OWN_PLAYER_MESSAGE)]
    assert first["match"] is None
    assert second["result"] == "recorded"
    assert third["result"] == "failed"
    assert _issues(third) == [(["playerB2Id"], "own_player", OWN_PLAYER_MESSAGE)]
    assert fourth["result"] == "recorded"
    recorded = Match.objects.filter(submission_batch=stored.submission_batch)
    assert recorded.count() == 2
    assert not recorded.filter(participants__player=own).exists()


def test_another_members_upload_records_the_row() -> None:
    event, member = organizer_member()
    _, other_member = organizer_member()
    own: Player = PlayerFactory.create(account=other_member)
    a = PlayerFactory.create()
    results_file = upload(member, event, [row(own, a, 7)])

    process_results_file(results_file.pk)

    (result,) = ResultsFile.objects.get(pk=results_file.pk).report
    assert result["result"] == "recorded"


def test_a_rerun_keeps_the_own_player_row_failed() -> None:
    event, member = organizer_member()
    own: Player = PlayerFactory.create(account=member)
    a, b, c = (PlayerFactory.create() for _ in range(3))
    results_file = upload(member, event, [row(a, own, 7), row(b, c, 5)])
    with mock.patch.object(results_files, "_finish"):
        process_results_file(results_file.pk)

    process_results_file(results_file.pk)

    stored = ResultsFile.objects.get(pk=results_file.pk)
    first, second = stored.report
    assert first["result"] == "failed"
    assert _issues(first) == [(["playerB1Id"], "own_player", OWN_PLAYER_MESSAGE)]
    assert second["result"] == "recorded"
    assert Match.objects.filter(submission_batch=stored.submission_batch).count() == 1
