"""``void_results_file`` and ``get_results_file_void`` (#761).

A member of the Event's verified Organizer voids a whole results file in
the background and reads how far it is. Everyone else gets the 404 of an
unknown code. Made-up data only.
"""

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest import mock

import pytest
from django.conf import settings
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.admin import age_mfa_steps
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.clubs.tests.factories import verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import tasks, workflow
from apps.matches.models import (
    BulkVoidRun,
    MatchFormat,
    MatchStatus,
    ResultsFile,
    ResultsFileStatus,
)
from apps.matches.tests.clock import PINNED_TODAY, pin_today
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.results_file_builders import moderator, organizer_member
from apps.matches.tests.results_file_void_builders import (
    AUTHORITY_LOSSES,
    REASON,
    matches_of,
    pairs,
    start,
    statuses,
    take_away,
    uploaded,
)
from apps.matches.tests.void_dispute_builders import member_of
from apps.matches.workflow import edit_match, run_bulk_void, void_submission_batch
from apps.public_ids.codes import CodeType, generate
from config.auth import STEP_UP_MESSAGE

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
FIELDS = {
    "results_file",
    "status",
    "total",
    "voided",
    "already_voided",
    "refused",
    "corrected_matches",
    "created_at",
    "finished_at",
}


@pytest.fixture
def owned() -> tuple[Event, User]:
    return organizer_member()


def _client(account: User, *, stale: bool = False) -> Client:
    client = Client()
    client.force_login(account)
    if stale:
        age_mfa_steps(client.session, settings.ORGANIZER_STEP_UP_SECONDS + 1)
    return client


def _path(code: str) -> str:
    return f"/api/v1/organizer/results-files/{code}/void"


def _void(client: Client, code: str, **body: Any) -> Any:
    return client.post(
        _path(code), body or {"reason": REASON}, content_type="application/json"
    )


def _counts(body: dict[str, Any]) -> tuple[int, int, int, int]:
    return body["total"], body["voided"], body["already_voided"], body["refused"]


# Voiding


def test_a_member_voids_a_file_another_member_uploaded(
    owned: tuple[Event, User], django_capture_on_commit_callbacks: Capture
) -> None:
    event, uploader = owned
    results_file = uploaded(uploader, event, pairs(3))
    client = _client(member_of(event))

    with (
        mock.patch.object(tasks.run_bulk_void, "delay") as delay,
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = _void(client, results_file.public_code)

    assert response.status_code == 202
    body = response.json()
    assert set(body) == FIELDS
    assert body["results_file"] == results_file.public_code
    assert body["status"] == "running"
    assert _counts(body) == (3, 0, 0, 0)
    assert body["finished_at"] is None
    assert statuses(results_file) == [MatchStatus.CONFIRMED] * 3
    run = BulkVoidRun.objects.get()
    delay.assert_called_once_with(run.pk)

    run_bulk_void(run.pk)

    body = client.get(_path(results_file.public_code)).json()
    assert body["status"] == "finished"
    assert _counts(body) == (3, 3, 0, 0)
    assert body["finished_at"] is not None
    assert body["corrected_matches"] == []


def test_the_task_runs_on_commit(
    owned: tuple[Event, User], django_capture_on_commit_callbacks: Capture
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(2))

    with django_capture_on_commit_callbacks(execute=True):
        assert _void(_client(member), results_file.public_code).status_code == 202

    assert statuses(results_file) == [MatchStatus.VOIDED] * 2


def test_the_file_reads_as_voided_when_it_was_still_pending(
    owned: tuple[Event, User],
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(1), process=False)
    client = _client(member)

    response = _void(client, results_file.public_code)

    assert response.status_code == 202
    report = client.get(f"/api/v1/organizer/results-files/{results_file.public_code}")
    assert report.json()["status"] == ResultsFileStatus.FAILED
    assert report.json()["error"] == "voided"


def test_a_second_void_while_the_first_runs_is_a_conflict(
    owned: tuple[Event, User],
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(2))
    client = _client(member)
    assert _void(client, results_file.public_code).status_code == 202

    again = _void(client, results_file.public_code)

    assert again.status_code == 409
    assert again.json()["code"] == "conflict"
    assert again.json()["message"] == workflow.BulkVoidRunning.message
    run_bulk_void(BulkVoidRun.objects.get().pk)
    third = _void(client, results_file.public_code)
    assert third.status_code == 202
    run_bulk_void(BulkVoidRun.objects.order_by("-pk")[0].pk)
    assert _counts(client.get(_path(results_file.public_code)).json()) == (2, 0, 2, 0)


def test_the_matches_that_replaced_a_voided_one_are_listed(
    owned: tuple[Event, User],
) -> None:
    event, member = owned
    players = pairs(2)
    results_file = uploaded(member, event, players)
    corrected = edit_match(
        matches_of(results_file)[0],
        actor=member,
        reason=REASON,
        format=MatchFormat.SINGLES,
        team_a=[players[0]],
        team_b=[players[1]],
        games=((11, 2),),
        played_on=WORKFLOW_PLAYED_ON,
        as_organizer=True,
    )
    run_bulk_void(start(results_file, member).pk)

    body = _client(member).get(_path(results_file.public_code)).json()

    assert _counts(body) == (2, 1, 1, 0)
    assert body["corrected_matches"] == [corrected.public_code]


# Refusals


@pytest.mark.parametrize("loss", AUTHORITY_LOSSES)
def test_a_member_without_authority_gets_404(
    owned: tuple[Event, User], loss: str
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(1))
    start(results_file, member)
    client = _client(member)
    take_away(loss, event, member)
    expected = 401 if loss == "deactivated" else 404

    voided = _void(client, results_file.public_code)
    read = client.get(_path(results_file.public_code))

    assert (voided.status_code, read.status_code) == (expected, expected)
    if expected == 404:
        assert voided.json() == read.json() == NOT_FOUND
    assert BulkVoidRun.objects.count() == 1


@pytest.mark.parametrize("who", ["stranger", "moderator", "another organizer"])
def test_anyone_else_gets_the_404_of_an_unknown_code(
    owned: tuple[Event, User], who: str
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(1))
    start(results_file, member)
    if who == "another organizer":
        _event, account = organizer_member()
    else:
        account = moderator() if who == "moderator" else UserFactory.create()
        enroll_totp(account)
    client = _client(account)

    for code in (results_file.public_code, generate(CodeType.RESULTS_FILE)):
        for response in (_void(client, code), client.get(_path(code))):
            assert response.status_code == 404
            assert response.json() == NOT_FOUND
    assert BulkVoidRun.objects.count() == 1


def test_an_old_two_factor_step_is_refused_before_any_lookup(
    owned: tuple[Event, User],
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(1), process=False)
    client = _client(member, stale=True)

    for code in (results_file.public_code, generate(CodeType.RESULTS_FILE)):
        response = _void(client, code)
        assert response.status_code == 403
        assert response.json() == {
            "code": "reauthentication_required",
            "message": STEP_UP_MESSAGE,
            "errors": [],
        }

    assert not BulkVoidRun.objects.exists()
    stored = ResultsFile.objects.get(pk=results_file.pk)
    assert stored.status == ResultsFileStatus.PENDING


def test_reading_needs_no_recent_step(owned: tuple[Event, User]) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(1))
    start(results_file, member)

    response = _client(member, stale=True).get(_path(results_file.public_code))

    assert response.status_code == 200


def test_a_closed_window_is_a_conflict_for_a_member_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    event: Event = EventFactory.create(
        organizer=verified_organizer(), end_date=PINNED_TODAY - timedelta(days=31)
    )
    member = member_of(event)
    pin_today(monkeypatch, event.end_date)
    results_file = uploaded(member, event, pairs(1))
    run_bulk_void(start(results_file, member).pk)
    pin_today(monkeypatch)
    client = _client(member)

    refused = _void(client, results_file.public_code)

    assert refused.status_code == 409
    assert refused.json()["code"] == "change_window_closed"
    stranger = _client(UserFactory.create(mfa=True))
    assert _void(stranger, results_file.public_code).status_code == 404
    assert client.get(_path(results_file.public_code)).status_code == 200


@pytest.mark.parametrize("reason", ["", " \n", "a\x00b", "x" * 1001])
def test_a_bad_reason_is_a_422(owned: tuple[Event, User], reason: str) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(1))

    response = _void(_client(member), results_file.public_code, reason=reason)

    assert response.status_code == 422
    assert not BulkVoidRun.objects.exists()


# Reading


def test_a_file_nobody_voided_has_no_void(owned: tuple[Event, User]) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(1))

    assert _client(member).get(_path(results_file.public_code)).status_code == 404


def test_a_files_void_is_never_another_files(owned: tuple[Event, User]) -> None:
    event, member = owned
    voided, untouched = (uploaded(member, event, pairs(count)) for count in (1, 2))
    other_event, other_member = organizer_member()
    theirs = uploaded(other_member, other_event, pairs(3))
    start(voided, member)
    start(theirs, other_member)
    client = _client(member)

    assert client.get(_path(untouched.public_code)).status_code == 404
    shown = client.get(_path(voided.public_code))
    assert shown.status_code == 200
    assert shown.json()["results_file"] == voided.public_code
    assert shown.json()["total"] == 1


def test_a_moderators_void_is_never_shown(owned: tuple[Event, User]) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(1))
    void_submission_batch(
        results_file.submission_batch, actor=moderator(), reason=REASON
    )
    client = _client(member)

    assert client.get(_path(results_file.public_code)).status_code == 404


def test_the_answer_holds_no_reason_and_no_requester(
    owned: tuple[Event, User],
) -> None:
    event, member = owned
    results_file = uploaded(member, event, pairs(1))
    start(results_file, member)

    response = _client(member_of(event)).get(_path(results_file.public_code))

    assert set(response.json()) == FIELDS
    assert REASON not in response.content.decode()
    assert member.email not in response.content.decode()
