"""The Organizer change window applies to CSV uploads (#585).

An upload for an Event that ended more than ``ORGANIZER_CHANGE_WINDOW_DAYS``
days ago (UTC) is refused, with nothing written, after the member check,
so a non-member still gets the unknown-code 404. The window applies
during the Organizer's trial too. Made-up data only.
"""

import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from unittest import mock

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import tasks
from apps.matches.models import ResultsFile, SubmissionBatch
from apps.matches.permissions import ORGANIZER_CHANGE_WINDOW_DAYS, MatchPermissionDenied
from apps.matches.results_files import ChangeWindowClosed
from apps.matches.tests.clock import PINNED_TODAY, pin_today
from apps.matches.tests.results_file_builders import row, upload
from apps.openapi.schema import render_schema
from apps.players.tests.factories import PlayerFactory
from config.conflicts import ERROR_CODES_KEY

pytestmark = pytest.mark.django_db

WINDOW_MESSAGE = "The Event ended more than 30 days ago, so its matches cannot change."


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    """The API throttles use the cache."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def queued() -> Iterator[Any]:
    with mock.patch.object(tasks.process_results_file, "delay") as patched:
        yield patched


def _event(days_ago: int, *, trial: bool = False) -> Event:
    today = PINNED_TODAY
    made: Event = EventFactory.create(
        organizer=verified_organizer(trial=trial),
        start_date=today - timedelta(days=days_ago + 5),
        end_date=today - timedelta(days=days_ago),
    )
    return made


def _member(event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=account)
    return account


def _rows() -> list[list[str]]:
    return [row(PlayerFactory.create(), PlayerFactory.create(), 7)]


@pytest.fixture
def pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    pin_today(monkeypatch)


# Service


@pytest.mark.usefixtures("pinned")
def test_an_upload_past_the_window_is_refused_with_nothing_written(
    queued: Any, django_capture_on_commit_callbacks: Any
) -> None:
    event = _event(ORGANIZER_CHANGE_WINDOW_DAYS + 1)
    member = _member(event)
    rows = _rows()
    before = AuditEvent.objects.count()

    with (
        django_capture_on_commit_callbacks(execute=True) as callbacks,
        pytest.raises(ChangeWindowClosed) as raised,
    ):
        upload(member, event, rows)

    assert str(raised.value) == WINDOW_MESSAGE
    assert ChangeWindowClosed.message == WINDOW_MESSAGE
    assert not ResultsFile.objects.exists()
    assert not SubmissionBatch.objects.exists()
    assert AuditEvent.objects.count() == before
    assert callbacks == []
    queued.assert_not_called()


@pytest.mark.usefixtures("pinned")
def test_an_upload_on_the_thirtieth_day_is_accepted(queued: Any) -> None:
    event = _event(ORGANIZER_CHANGE_WINDOW_DAYS)
    member = _member(event)

    results_file = upload(member, event, _rows())

    assert ResultsFile.objects.filter(pk=results_file.pk).exists()


@pytest.mark.usefixtures("pinned")
def test_a_non_member_past_the_window_is_denied_first() -> None:
    event = _event(ORGANIZER_CHANGE_WINDOW_DAYS + 1)
    outsider: User = UserFactory.create()

    with pytest.raises(MatchPermissionDenied):
        upload(outsider, event, _rows())


@pytest.mark.usefixtures("pinned")
def test_the_window_applies_during_the_trial() -> None:
    event = _event(ORGANIZER_CHANGE_WINDOW_DAYS + 1, trial=True)
    member = _member(event)

    with pytest.raises(ChangeWindowClosed):
        upload(member, event, _rows())


# API

ORGANIZER = "/api/v1/organizer"


def _post(account: User, event: Event) -> Any:
    client = Client()
    client.force_login(account)
    data = {"file": SimpleUploadedFile("results.csv", b"made-up", "text/csv")}
    return client.post(f"{ORGANIZER}/events/{event.public_code}/results-files", data)


@pytest.mark.usefixtures("pinned")
def test_the_api_answers_409_past_the_window(queued: Any) -> None:
    event = _event(ORGANIZER_CHANGE_WINDOW_DAYS + 1)
    member = _member(event)

    response = _post(member, event)

    assert response.status_code == 409
    assert response.json()["code"] == "change_window_closed"
    assert response.json()["message"] == WINDOW_MESSAGE
    assert not ResultsFile.objects.exists()
    assert not SubmissionBatch.objects.exists()
    queued.assert_not_called()


@pytest.mark.usefixtures("pinned")
def test_the_api_accepts_an_upload_on_the_thirtieth_day(queued: Any) -> None:
    event = _event(ORGANIZER_CHANGE_WINDOW_DAYS)
    member = _member(event)

    assert _post(member, event).status_code == 202


@pytest.mark.usefixtures("pinned")
def test_the_api_answers_a_non_member_past_the_window_with_404() -> None:
    event = _event(ORGANIZER_CHANGE_WINDOW_DAYS + 1)
    outsider: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=verified_organizer(), account=outsider)

    response = _post(outsider, event)

    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


@pytest.mark.usefixtures("pinned")
def test_the_api_answers_a_trial_organizer_past_the_window_with_409() -> None:
    event = _event(ORGANIZER_CHANGE_WINDOW_DAYS + 1, trial=True)
    member = _member(event)

    response = _post(member, event)

    assert response.status_code == 409
    assert response.json()["code"] == "change_window_closed"


def test_the_operation_documents_the_409() -> None:
    document = json.loads(render_schema())
    operation = next(
        operation
        for methods in document["paths"].values()
        for operation in methods.values()
        if operation.get("operationId") == "create_results_file"
    )
    responses = operation["responses"]

    assert {"202", "403", "404", "409", "413"} <= set(responses)
    assert responses["409"][ERROR_CODES_KEY] == ["change_window_closed"]
