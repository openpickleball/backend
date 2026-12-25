"""An Event's Results Files, and its matches by file and status (#762).

A member of the Event's verified Organizer lists the Event's results
files (``list_event_results_files``) and filters the Event's matches by
file and by status (``list_event_matches``). Anyone else gets the same
404 as an unknown Event. Made-up data only.
"""

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.models import Permission
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.admin import age_mfa_steps
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import MemberRole
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    Match,
    MatchFormat,
    ResultsFile,
    ResultsFileStatus,
    SubmissionBatch,
)
from apps.matches.results_files import process_results_file
from apps.matches.services import record_match
from apps.matches.tests.factories import void_for_test
from apps.matches.tests.results_file_builders import row, upload
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate

pytestmark = pytest.mark.django_db

ORGANIZER = "/api/v1/organizer"
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}


def _member(event: Event, *, role: str = MemberRole.ADMIN, **kwargs: Any) -> User:
    member: User = UserFactory.create()
    OrganizerMemberFactory.create(
        organizer=event.organizer, account=member, role=role, **kwargs
    )
    return member


@pytest.fixture
def member(event: Event) -> User:
    return _member(event)


def _client(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _row(*, played_on: str = "2026-06-01", label: str = "") -> list[str]:
    """A singles row of two new players."""
    cells = row(PlayerFactory.create(), PlayerFactory.create(), 5)
    cells[2] = label
    cells[3] = played_on
    return cells


def _matches(client: Client, event: Event | str, **query: Any) -> Any:
    code = event if isinstance(event, str) else event.public_code
    return client.get(f"{ORGANIZER}/events/{code}/matches", query)


def _files(client: Client, event: Event | str, **query: Any) -> Any:
    code = event if isinstance(event, str) else event.public_code
    return client.get(f"{ORGANIZER}/events/{code}/results-files", query)


def _report(client: Client, code: str) -> Any:
    return client.get(f"{ORGANIZER}/results-files/{code}")


def _bad_row() -> list[str]:
    """A row whose one game is a tie, so it fails."""
    cells = _row()
    cells[13] = "11"
    return cells


def _codes(response: Any) -> list[str]:
    assert response.status_code == 200, response.json()
    return [item["code"] for item in response.json()["items"]]


Read = Callable[..., Any]
both_reads = pytest.mark.parametrize("read", [_files, _matches])


# The label of a match.


def test_each_match_has_its_event_label(event: Event, member: User) -> None:
    rows = [_row(label="Made-up Round 1"), _row()]
    process_results_file(upload(member, event, rows).pk)

    response = _matches(_client(member), event)

    assert response.status_code == 200
    labels = [item["event_label"] for item in response.json()["items"]]
    assert sorted(labels) == ["", "Made-up Round 1"]


# An Event's results files.


@pytest.mark.parametrize("role", [MemberRole.ADMIN, MemberRole.MATCH_MANAGER])
def test_a_member_lists_the_event_s_files_newest_first(
    event: Event, member: User, role: str
) -> None:
    files = [upload(member, event, [_row()]) for _ in range(3)]
    other_event: Event = EventFactory.create(organizer=event.organizer)
    upload(member, other_event, [_row()])
    # A bulk request's batch has no file.
    SubmissionBatch.objects.create(submitted_by_user=member, event=event)

    response = _files(_client(_member(event, role=role)), event)

    assert _codes(response) == [file.public_code for file in reversed(files)]
    assert response.json()["count"] == 3


def test_files_of_one_moment_list_the_later_one_first(
    event: Event, member: User
) -> None:
    files = [upload(member, event, [_row()]) for _ in range(3)]
    ResultsFile.objects.update(created_at=timezone.now())

    response = _files(_client(member), event)

    assert _codes(response) == [file.public_code for file in reversed(files)]


def test_the_files_come_in_pages(event: Event, member: User) -> None:
    files = [upload(member, event, [_row()]) for _ in range(3)]

    response = _files(_client(member), event, limit=1, offset=1)

    assert _codes(response) == [files[1].public_code]
    assert response.json()["count"] == 3


def test_a_file_shows_exactly_its_summary(event: Event, member: User) -> None:
    file = upload(member, event, [_row()])
    process_results_file(file.pk)
    file.refresh_from_db()

    [item] = _files(_client(member), event).json()["items"]

    assert file.processed_at is not None
    assert item.keys() == {
        "code",
        "status",
        "error",
        "created_at",
        "processed_at",
        "recorded",
        "duplicates",
        "failed",
        "can_read_report",
    }
    assert item["code"] == file.public_code


def _done(event: Event, member: User) -> ResultsFile:
    """Two rows recorded, one a duplicate, and three failed."""
    earlier = _row()
    process_results_file(upload(member, event, [earlier]).pk)
    rows = [_row(), earlier, _row(), *(_bad_row() for _ in range(3))]
    file = upload(member, event, rows)
    process_results_file(file.pk)
    return file


def _pending_partway(event: Event, member: User) -> ResultsFile:
    """A pending file with one row done, as processing leaves it."""
    done = _done(event, member)
    file = upload(member, event, [_row(), _row()])
    done.refresh_from_db()
    ResultsFile.objects.filter(pk=file.pk).update(report=done.report[:1])
    return file


def _failed_whole(event: Event, member: User) -> ResultsFile:
    file = upload(member, event, [])
    process_results_file(file.pk)
    return file


@pytest.mark.parametrize(
    ("make", "status", "error", "counts"),
    [
        (_done, ResultsFileStatus.DONE, None, (2, 1, 3)),
        (_pending_partway, ResultsFileStatus.PENDING, None, (1, 0, 0)),
        (_failed_whole, ResultsFileStatus.FAILED, "no_rows", (0, 0, 0)),
    ],
)
def test_a_summary_agrees_with_the_file_s_report(
    event: Event,
    member: User,
    make: Callable[[Event, User], ResultsFile],
    status: str,
    error: str | None,
    counts: tuple[int, int, int],
) -> None:
    file = make(event, member)
    client = _client(member)

    item = _files(client, event).json()["items"][0]

    report = _report(client, file.public_code).json()
    assert item.pop("can_read_report") is True
    assert item == {key: report[key] for key in item}
    assert (item["status"], item["error"]) == (status, error)
    assert (item["recorded"], item["duplicates"], item["failed"]) == counts


def test_only_the_uploader_can_read_a_listed_file_s_report(
    event: Event, member: User
) -> None:
    file = upload(member, event, [_row()])
    uploader, second = _client(member), _client(_member(event))

    [own] = _files(uploader, event).json()["items"]
    [other] = _files(second, event).json()["items"]

    assert own["can_read_report"] is True
    assert _report(uploader, file.public_code).status_code == 200
    assert other["can_read_report"] is False
    assert _report(second, file.public_code).status_code == 404


# The list's queries for any number of files: the session and the Account,
# the Event and the member check, and the page's count and files.
FILE_LIST_QUERIES = 9


@pytest.mark.parametrize("uploaded", [1, 4])
def test_the_file_list_takes_a_fixed_number_of_queries(
    event: Event, member: User, django_assert_num_queries: Any, uploaded: int
) -> None:
    for _ in range(uploaded):
        process_results_file(upload(member, event, [_row(), _bad_row()]).pk)
    client = _client(member)

    with django_assert_num_queries(FILE_LIST_QUERIES):
        response = _files(client, event)

    assert response.json()["count"] == uploaded


def test_the_file_list_never_loads_the_file_or_its_report(
    event: Event, member: User
) -> None:
    process_results_file(upload(member, event, [_row()]).pk)
    client = _client(member)

    with CaptureQueriesContext(connection) as queries:
        assert _files(client, event).status_code == 200

    reads = [
        query["sql"]
        for query in queries.captured_queries
        if 'FROM "matches_resultsfile"' in query["sql"]
    ]
    [count, page] = reads
    assert "jsonb" not in count
    assert '"matches_resultsfile"."content"' not in page
    # The report is only ever an argument of the counts.
    column = '"matches_resultsfile"."report"'
    assert page.count(column) == page.count(f"jsonb_path_query_array({column}") == 3


# Who may read either list.


def _moderator() -> User:
    account: User = UserFactory.create(mfa=True)
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="matches", codename="moderate_match"
        )
    )
    return account


def _refused(event: Event) -> list[User]:
    other: Event = EventFactory.create(organizer=verified_organizer())
    return [
        UserFactory.create(),
        _member(event, mfa=False),
        _member(event, hold_ends_at=timezone.now() + timedelta(hours=1)),
        _member(other),
        _moderator(),
    ]


@both_reads
def test_anyone_else_gets_404(event: Event, member: User, read: Read) -> None:
    upload(member, event, [_row()])

    for account in _refused(event):
        response = read(_client(account), event)
        assert response.status_code == 404
        assert response.json() == NOT_FOUND


@both_reads
def test_an_unknown_event_gets_the_same_404(member: User, read: Read) -> None:
    client = _client(member)

    for code in (generate(CodeType.EVENT), "not-a-code"):
        response = read(client, code)
        assert response.status_code == 404
        assert response.json() == NOT_FOUND


@both_reads
def test_an_unverified_organizer_s_member_gets_404(
    event: Event, member: User, read: Read
) -> None:
    upload(member, event, [_row()])
    verifier = event.organizer.verified_by
    assert verifier is not None
    unverify_organizer(event.organizer, actor=verifier)

    assert read(_client(member), event).status_code == 404


@both_reads
def test_a_signed_out_read_is_401(event: Event, read: Read) -> None:
    assert read(Client(), event).status_code == 401


@both_reads
def test_a_member_in_trial_may_read(read: Read) -> None:
    event: Event = EventFactory.create(organizer=verified_organizer(trial=True))
    member = _member(event)
    process_results_file(upload(member, event, [_row()]).pk)

    assert len(_codes(read(_client(member), event))) == 1


@both_reads
def test_an_old_two_factor_step_may_read(
    event: Event, member: User, read: Read
) -> None:
    client = _client(member)
    age_mfa_steps(client.session, settings.ORGANIZER_STEP_UP_SECONDS + 1)

    assert read(client, event).status_code == 200


# An Event's matches by file and by status.


def _processed(event: Event, member: User, rows: list[list[str]]) -> ResultsFile:
    file = upload(member, event, rows)
    process_results_file(file.pk)
    return file


def _single_match(event: Event, member: User, played_on: date) -> Match:
    """A match of the Event that no file recorded."""
    return record_match(
        format=MatchFormat.SINGLES,
        team_a=[PlayerFactory.create()],
        team_b=[PlayerFactory.create()],
        games=((11, 4),),
        played_on=played_on,
        submitted_by_user=member,
        event=event,
    ).match


def _in_file_order(file: ResultsFile) -> list[Match]:
    return list(
        Match.objects.filter(submission_batch_id=file.submission_batch_id).order_by(
            "sequence"
        )
    )


def _public(matches: list[Match]) -> list[str]:
    return [match.public_code for match in matches]


def _mixed_dates() -> list[list[str]]:
    """Rows whose order in the file is not newest first."""
    return [_row(played_on=day) for day in ("2026-05-30", "2026-06-01", "2026-05-31")]


def test_a_file_s_matches_come_in_the_order_of_the_file(
    event: Event, member: User
) -> None:
    file = _processed(event, member, _mixed_dates())
    _processed(event, member, [_row()])
    _single_match(event, member, date(2026, 6, 1))

    response = _matches(_client(member), event, results_file=file.public_code)

    matches = _in_file_order(file)
    assert len(matches) == 3
    assert _codes(response) == _public(matches)
    assert response.json()["count"] == 3
    assert {item["results_file"] for item in response.json()["items"]} == {
        file.public_code
    }


def test_without_a_filter_every_match_is_listed_newest_first(
    event: Event, member: User
) -> None:
    file = _processed(event, member, _mixed_dates())
    single = _single_match(event, member, date(2026, 5, 29))

    response = _matches(_client(member), event)

    first, second, third = _in_file_order(file)
    assert _codes(response) == _public([second, third, first, single])


def test_a_status_lists_only_its_matches_newest_first(
    event: Event, member: User
) -> None:
    first, second, third = _in_file_order(_processed(event, member, _mixed_dates()))
    void_for_test(second)
    client = _client(member)

    voided = _matches(client, event, status="voided")
    confirmed = _matches(client, event, status="confirmed")

    assert _codes(voided) == [second.public_code]
    assert _codes(confirmed) == _public([third, first])


def test_several_statuses_list_the_matches_in_any_of_them(
    event: Event, member: User
) -> None:
    first, second, third = _in_file_order(_processed(event, member, _mixed_dates()))
    void_for_test(second)
    client = _client(member)

    either = _matches(client, event, status=["voided", "confirmed"])
    neither = _matches(client, event, status=["pending", "disputed"])

    assert _codes(either) == _public([second, third, first])
    assert _codes(neither) == []


def test_a_file_and_a_status_combine_as_and(event: Event, member: User) -> None:
    file = _processed(event, member, _mixed_dates())
    first, second, third = _in_file_order(file)
    void_for_test(second)
    void_for_test(_single_match(event, member, date(2026, 6, 1)))
    client = _client(member)

    voided = _matches(client, event, results_file=file.public_code, status="voided")
    confirmed = _matches(
        client, event, results_file=file.public_code, status="confirmed"
    )

    assert _codes(voided) == [second.public_code]
    assert _codes(confirmed) == _public([first, third])


def test_a_file_that_recorded_nothing_lists_no_match(
    event: Event, member: User
) -> None:
    pending = upload(member, event, [_row()])
    _single_match(event, member, date(2026, 6, 1))

    response = _matches(_client(member), event, results_file=pending.public_code)

    assert _codes(response) == []


def test_a_file_s_code_may_be_typed_loosely(event: Event, member: User) -> None:
    file = _processed(event, member, [_row()])
    typed = file.public_code.lower().replace("-", " ")

    response = _matches(_client(member), event, results_file=typed)

    assert _codes(response) == _public(_in_file_order(file))


def test_every_code_that_is_not_the_event_s_file_gets_one_answer(
    event: Event, member: User
) -> None:
    # The same Organizer and the same uploader: only the Event differs.
    other_event: Event = EventFactory.create(organizer=event.organizer)
    others = _processed(other_event, member, [_row()])
    client = _client(member)

    for code in (
        others.public_code,
        generate(CodeType.RESULTS_FILE),
        event.public_code,
        "not-a-code",
        "",
    ):
        response = _matches(client, event, results_file=code)
        assert response.status_code == 422
        assert response.json() == {
            "code": "validation_error",
            "message": "The request is not valid.",
            "errors": [
                {
                    "field": "query.results_file",
                    "code": "invalid",
                    "message": "This Event has no results file with this OPEN Code.",
                }
            ],
        }


def test_an_unknown_status_is_a_422(event: Event, member: User) -> None:
    response = _matches(_client(member), event, status=["voided", "made-up"])

    assert response.status_code == 422
    [error] = response.json()["errors"]
    assert error["field"] == "query.status.1"
    assert error["code"] == "invalid_choice"


def test_a_refused_actor_learns_nothing_about_a_file(
    event: Event, member: User
) -> None:
    file = _processed(event, member, [_row()])

    for account in _refused(event):
        client = _client(account)
        for code in (file.public_code, generate(CodeType.RESULTS_FILE), "not-a-code"):
            response = _matches(client, event, results_file=code)
            assert response.status_code == 404
            assert response.json() == NOT_FOUND


# LIST_QUERIES of test_organizer_event_matches.py and the file's lookup.
FILTERED_LIST_QUERIES = 15


@pytest.mark.parametrize("size", [1, 4])
def test_a_filtered_list_takes_a_fixed_number_of_queries(
    event: Event, member: User, django_assert_num_queries: Any, size: int
) -> None:
    file = _processed(event, member, [_row() for _ in range(size)])
    _single_match(event, member, date(2026, 6, 1))
    client = _client(member)

    with django_assert_num_queries(FILTERED_LIST_QUERIES):
        response = _matches(
            client, event, results_file=file.public_code, status="confirmed"
        )

    assert response.json()["count"] == size


def test_a_filtered_list_never_loads_a_file_or_its_report(
    event: Event, member: User
) -> None:
    file = _processed(event, member, [_row()])
    client = _client(member)

    with CaptureQueriesContext(connection) as queries:
        response = _matches(client, event, results_file=file.public_code)

    assert _codes(response) == _public(_in_file_order(file))
    for query in queries.captured_queries:
        assert '"matches_resultsfile"."content"' not in query["sql"]
        assert '"matches_resultsfile"."report"' not in query["sql"]
