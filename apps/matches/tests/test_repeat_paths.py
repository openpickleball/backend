"""Repeat matches through every submission path (#712, ADR 0148): the
partner endpoints and the results file upload. Made-up data only.

``test_repeat_matches.py`` covers the rule itself. These check that each
path passes what the rule needs, and settles the hold a refusal answers.
"""

from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any
from unittest import mock

import pytest
from django.test import Client

from apps.accounts.models import User
from apps.audit.models import AuditAction, AuditEvent
from apps.events.models import Event
from apps.matches import results_files, tasks
from apps.matches.models import Match, MatchStatus, ResultsFile
from apps.matches.results_files import process_results_file
from apps.matches.tests.factories import direct_application
from apps.matches.tests.repeat_builders import (
    counted,
    live,
    member_of,
    open_holds,
    singles_report,
)
from apps.matches.tests.results_file_builders import organizer_member, row, upload
from apps.matches.tests.test_partner_api import MATCHES, _headers, _token
from apps.partners.models import PartnerApplication
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

BULK = f"{MATCHES}/bulk"
CHECK = f"{BULK}/check"


@pytest.fixture(autouse=True)
def no_queue() -> Iterator[Any]:
    with mock.patch.object(tasks.process_results_file, "delay") as patched:
        yield patched


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create(), PlayerFactory.create()]


def _row(players: Sequence[Player], loser: int) -> list[str]:
    return row(players[0], players[1], loser)


def _payload(players: Sequence[Player], loser: int, external_id: str) -> dict[str, Any]:
    """The match ``results_file_builders.row`` describes, sent directly."""
    return {
        "external_id": external_id,
        "format": "singles",
        "team_a": [{"code": players[0].public_code}],
        "team_b": [{"code": players[1].public_code}],
        "games": [{"team_a": 11, "team_b": loser}],
        "played_on": "2026-06-01",
        "match_type": "tournament",
    }


def _post(application: PartnerApplication, path: str, body: object) -> "Response":
    return Client().post(
        path,
        body,
        content_type="application/json",
        headers=_headers(_token(application, "matches:read matches:write")),
    )


def _single(application: PartnerApplication, *items: dict[str, Any]) -> list[int]:
    return [_post(application, MATCHES, item).status_code for item in items]


def _bulk(application: PartnerApplication, *items: dict[str, Any]) -> list[int]:
    data = _post(application, BULK, {"matches": list(items)}).json()
    failed = {item["external_id"] for item in data["failed"]}
    return [409 if item["external_id"] in failed else 201 for item in items]


def _processed(member: User, event: Event, rows: Sequence[list[str]]) -> list[str]:
    results_file = upload(member, event, rows)
    process_results_file(results_file.pk)
    stored = ResultsFile.objects.get(pk=results_file.pk)
    return [result["result"] for result in stored.report]


@pytest.mark.parametrize("send", [_single, _bulk], ids=["single", "bulk"])
def test_one_app_sends_both_matches(send: Any, players: list[Player]) -> None:
    app = direct_application(trial=False)
    items = [_payload(players, 7, "made-up-1"), _payload(players, 7, "made-up-2")]

    assert send(app, *items) == [201, 201]
    assert send(app, *items) == [409, 409]

    assert (counted(), live()) == (2, 2)


@pytest.mark.parametrize("second", [_single, _bulk], ids=["single", "bulk"])
@pytest.mark.parametrize("losers", [(7, 5), (5, 7)])
def test_two_apps_send_the_same_two_matches(
    second: Any, losers: tuple[int, int], players: list[Player]
) -> None:
    """The second app's first match with other scores is held until its
    second one, refused as a copy, says they are two."""
    one, two = direct_application(trial=False), direct_application(trial=False)
    _single(one, _payload(players, 7, "made-up-1"))
    sent = [_payload(players, loser, f"made-up-{loser}") for loser in losers]

    second(two, *sent)
    _single(one, _payload(players, 5, "made-up-2"))

    assert (counted(), live(), open_holds()) == (2, 2, 0)


def test_the_bulk_check_settles_nothing(players: list[Player]) -> None:
    one, two = direct_application(trial=False), direct_application(trial=False)
    _single(one, _payload(players, 7, "made-up-1"))
    _single(two, _payload(players, 5, "made-up-2"))
    assert open_holds() == 1

    body = {"matches": [_payload(players, 7, "made-up-3")]}
    data = _post(two, CHECK, body).json()

    assert [item["code"] for item in data["failed"]] == ["duplicate_match"]
    assert (counted(), open_holds()) == (0, 1)


def test_a_file_holds_a_pool_and_a_medal_match(players: list[Player]) -> None:
    event, member = organizer_member()
    rows = [_row(players, 7), _row(players, 5)]

    assert _processed(member, event, rows) == ["recorded", "recorded"]
    assert _processed(member, event, rows) == ["duplicate", "duplicate"]
    assert _processed(member_of(event), event, rows) == ["duplicate", "duplicate"]

    assert (counted(), live(), open_holds()) == (2, 2, 0)


def test_a_file_and_an_app_send_the_same_two_matches(players: list[Player]) -> None:
    event, member = organizer_member()
    app = direct_application(trial=False)
    _single(app, _payload(players, 5, "made-up-1"))

    results = _processed(member, event, [_row(players, 7), _row(players, 5)])
    again = _single(app, _payload(players, 7, "made-up-2"))

    assert (results, again) == (["recorded", "duplicate"], [409])
    assert (counted(), live(), open_holds()) == (2, 2, 0)


def test_an_app_first_held_by_a_files_match_counts_once_it_sends_both(
    players: list[Player],
) -> None:
    event, member = organizer_member()
    app = direct_application(trial=False)
    _processed(member, event, [_row(players, 7)])
    _single(app, _payload(players, 5, "made-up-1"))
    assert counted() == 0

    assert _single(app, _payload(players, 7, "made-up-2")) == [409]

    assert (counted(), open_holds()) == (2, 0)
    [event_row] = AuditEvent.objects.filter(action=AuditAction.MATCH_FLAG_RESOLVE)
    assert event_row.actor_application == app
    own = Match.objects.get(submitted_by_application=app)
    after = event_row.after or {}
    assert (after["resolution"], after["rule"], after["match"]) == (
        "approved",
        "sent_separately",
        own.public_code,
    )


def test_a_row_whose_player_is_unknown_speaks_for_no_match(
    players: list[Player],
) -> None:
    """Its match is never recorded, so the file does not list it."""
    event, member = organizer_member()
    app = direct_application(trial=False)
    _single(app, _payload(players, 5, "made-up-1"))
    stranger = _row(players, 5)
    stranger[9] = "P-0000-0000"

    results = _processed(member, event, [_row(players, 7), stranger])

    assert results == ["recorded", "failed"]
    assert counted() == 0


def test_a_file_stopped_midway_goes_on(players: list[Player]) -> None:
    event, member = organizer_member()
    results_file = upload(member, event, [_row(players, 7), _row(players, 5)])
    real = results_files._process_row

    def first_only(results_file_id: int, parsed: Any, *args: Any, **kwargs: Any) -> Any:
        if parsed.sequence > 1:
            raise RuntimeError
        return real(results_file_id, parsed, *args, **kwargs)

    with (
        mock.patch.object(results_files, "_process_row", first_only),
        pytest.raises(RuntimeError),
    ):
        process_results_file(results_file.pk)
    assert live() == 1

    process_results_file(results_file.pk)

    stored = ResultsFile.objects.get(pk=results_file.pk)
    assert [result["result"] for result in stored.report] == ["recorded", "recorded"]
    assert (counted(), live()) == (2, 2)


def test_a_players_report_stops_no_row(players: list[Player]) -> None:
    event, member = organizer_member()
    reported = singles_report(players, ((11, 7),))

    assert _processed(member, event, [_row(players, 7)]) == ["recorded"]

    reported.refresh_from_db()
    assert reported.status == MatchStatus.PENDING
    assert counted() == 1
