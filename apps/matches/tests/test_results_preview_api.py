"""The results file preview at /api/v1/organizer/ (#760).

``preview_results_file`` takes the upload's form and gives the report the
upload would give, storing nothing. Its access checks are the upload's.
Made-up data only.
"""

import io
import json
from datetime import timedelta
from typing import Any
from unittest import mock

import pytest
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.admin import age_mfa_steps
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerFactory
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import results_files
from apps.matches.models import Match, ResultsFile, SubmissionBatch
from apps.matches.results_files import MAX_FILE_BYTES
from apps.matches.tests.repeat_builders import S1, S2, ResultsSheet, member_of
from apps.matches.tests.results_file_builders import organizer_member
from apps.matches.tests.results_preview_builders import a_row, csv_file
from apps.matches.upload_limits import MAX_REQUEST_BYTES
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from config.auth import STEP_UP_MESSAGE

pytestmark = pytest.mark.django_db

NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
TOO_LARGE = {
    "code": "too_large",
    "message": results_files.FILE_TOO_LARGE,
    "errors": [],
}


@pytest.fixture
def owned() -> tuple[Event, User]:
    return organizer_member()


@pytest.fixture
def event(owned: tuple[Event, User]) -> Event:
    return owned[0]


@pytest.fixture
def client(owned: tuple[Event, User]) -> Client:
    return _client(owned[1])


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


def _client(account: User, *, stale: bool = False) -> Client:
    client = Client()
    client.force_login(account)
    if stale:
        age_mfa_steps(client.session, settings.ORGANIZER_STEP_UP_SECONDS + 1)
    return client


def _path(code: str) -> str:
    return f"/api/v1/organizer/events/{code}/results-files/preview"


def _form(content: bytes = b"made-up", **fields: Any) -> dict[str, Any]:
    return {"file": SimpleUploadedFile("results.csv", content, "text/csv"), **fields}


def _preview(client: Client, code: str, content: bytes, **fields: Any) -> Any:
    return client.post(_path(code), _form(content, **fields))


def _nothing_stored() -> bool:
    return not ResultsFile.objects.exists() and not SubmissionBatch.objects.exists()


# The answer


def test_a_member_sees_what_the_file_would_do(
    event: Event, client: Client, players: list[Player]
) -> None:
    pair = players[:2]
    content = csv_file(
        [a_row(players, S1), a_row(players, S1), a_row(pair, ((11, 11),))]
    )

    response = _preview(client, event.public_code, content)

    assert response.status_code == 200, response.content
    body = response.json()
    assert set(body) == {"error", "recorded", "duplicates", "failed", "rows"}
    assert body["error"] is None
    assert (body["recorded"], body["duplicates"], body["failed"]) == (1, 1, 1)
    new, again, tie = body["rows"]
    assert new == {
        "row": 2,
        "sequence": 1,
        "result": "recorded",
        "match": None,
        "issues": [],
        "warnings": [],
    }
    assert (again["result"], again["match"]) == ("duplicate", None)
    assert again["issues"][0]["message"].startswith("This match was already submitted.")
    assert (tie["result"], tie["issues"][0]["code"]) == ("failed", "tie")
    assert _nothing_stored()
    assert not Match.objects.exists()


def test_the_options_of_the_upload_apply(
    event: Event, client: Client, players: list[Player]
) -> None:
    content = csv_file([a_row(players, ((15, 14),))])

    default = _preview(client, event.public_code, content).json()
    chosen = _preview(
        client, event.public_code, content, game_target="15", win_by="1", score_cap="21"
    ).json()

    assert (default["recorded"], chosen["recorded"]) == (0, 1)


def test_a_file_that_cannot_be_read_gives_its_error(
    event: Event, client: Client
) -> None:
    response = _preview(client, event.public_code, b"a,b\n")

    assert response.status_code == 200
    assert response.json() == {
        "error": "bad_header",
        "recorded": 0,
        "duplicates": 0,
        "failed": 0,
        "rows": [],
    }


@pytest.mark.parametrize("own", [True, False])
def test_an_existing_code_is_named_only_to_its_uploader(
    owned: tuple[Event, User], client: Client, players: list[Player], own: bool
) -> None:
    event, member = owned
    earlier = ResultsSheet(event, member if own else member_of(event), [(S1, None)])
    match = earlier.send(players, 0)

    response = _preview(client, event.public_code, csv_file([a_row(players, S1)]))

    [row] = response.json()["rows"]
    assert row["result"] == "duplicate"
    assert row["match"] == (match.public_code if own else None)
    assert (match.public_code in response.content.decode()) == own


def test_no_cell_of_the_file_is_repeated(
    event: Event, client: Client, players: list[Player]
) -> None:
    named = a_row(players, S1, names={0: "Zyxname One"})
    named[2] = "Zyxevent"
    broken = a_row(players, S2, names={1: "Zyxname Two"})
    broken[1], broken[3], broken[5], broken[12] = (
        "Zyxscoring",
        "Zyxdate",
        "Zyxcode",
        "Zyxscore",
    )
    broken[-1] = "Zyxnumber"
    unknown = a_row(players, S2)
    unknown[7] = generate(CodeType.PLAYER)

    response = _preview(
        client,
        event.public_code,
        csv_file([named, broken, unknown]),
        location="Zyxplace",
    )

    assert response.status_code == 200
    body = response.json()
    assert (body["recorded"], body["failed"]) == (1, 2)
    assert body["rows"][0]["warnings"][0]["code"] == "name_mismatch"
    text = json.dumps(body)
    assert "zyx" not in text.lower()
    assert unknown[7] not in text
    for player in players:
        assert player.public_code not in text
        assert player.display_name not in text


# Who may preview


def test_a_signed_out_preview_is_refused(event: Event) -> None:
    assert _preview(Client(), event.public_code, b"made-up").status_code == 401


def test_everyone_who_may_not_manage_the_event_gets_one_404(
    event: Event, client: Client
) -> None:
    unverified: Event = EventFactory.create(organizer=OrganizerFactory.create())
    outsider = _client(UserFactory.create(mfa=True))
    answers = [
        _preview(outsider, event.public_code, b"made-up"),
        _preview(_client(member_of(unverified)), unverified.public_code, b"made-up"),
        _preview(client, generate(CodeType.EVENT), b"made-up"),
        _preview(client, "E-NOPE", b"made-up"),
    ]

    for response in answers:
        assert response.status_code == 404
        assert response.json() == NOT_FOUND


def test_a_refusal_in_the_service_is_a_404(event: Event, client: Client) -> None:
    with mock.patch.object(results_files, "can_manage_events", return_value=False):
        response = _preview(client, event.public_code, b"made-up")

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def test_an_old_two_factor_step_is_refused_before_any_lookup(
    owned: tuple[Event, User],
) -> None:
    event, member = owned
    client = _client(member, stale=True)

    for code in (event.public_code, generate(CodeType.EVENT)):
        response = _preview(client, code, b"made-up")
        assert response.status_code == 403
        assert response.json() == {
            "code": "reauthentication_required",
            "message": STEP_UP_MESSAGE,
            "errors": [],
        }


def test_an_event_past_the_change_window_is_a_409(players: list[Player]) -> None:
    today = timezone.now().date()
    base, _member = organizer_member()
    event: Event = EventFactory.create(
        organizer=base.organizer,
        start_date=today - timedelta(days=40),
        end_date=today - timedelta(days=32),
    )

    response = _preview(
        _client(member_of(event)), event.public_code, csv_file([a_row(players, S1)])
    )

    assert response.status_code == 409
    assert response.json() == {
        "code": "change_window_closed",
        "message": results_files.WINDOW_MESSAGE,
        "errors": [],
    }


# The form


@pytest.mark.parametrize(
    ("fields", "named"),
    [
        ({"game_target": "12"}, "form.game_target"),
        ({"win_by": "3"}, "form.win_by"),
        ({"score_cap": "11"}, "form.score_cap"),
        ({"location": "x" * 201}, "form.location"),
    ],
)
def test_an_option_the_upload_refuses_is_a_422(
    event: Event, client: Client, fields: dict[str, str], named: str
) -> None:
    response = _preview(client, event.public_code, b"made-up", **fields)

    assert response.status_code == 422
    assert [item["field"] for item in response.json()["errors"]] == [named]


def test_a_missing_file_is_a_422(event: Event, client: Client) -> None:
    response = client.post(_path(event.public_code), {})

    assert response.status_code == 422
    assert [item["field"] for item in response.json()["errors"]] == ["file.file"]


# Size


class Unreadable(io.RawIOBase):
    """A request body that fails the test if anything reads it."""

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        raise AssertionError("The body was read.")


@pytest.mark.parametrize("slash", ["", "/"])
def test_a_declared_length_over_the_cap_is_refused_unread(
    event: Event, client: Client, slash: str
) -> None:
    extra: dict[str, Any] = {
        "CONTENT_LENGTH": str(MAX_REQUEST_BYTES + 1),
        "wsgi.input": Unreadable(),
    }

    response = client.post(f"{_path(event.public_code)}{slash}", _form(), **extra)

    assert response.status_code == 413
    assert response.json() == TOO_LARGE


def test_a_file_just_over_the_limit_is_a_413(event: Event, client: Client) -> None:
    response = _preview(client, event.public_code, b"x" * (MAX_FILE_BYTES + 1))

    assert response.status_code == 413
    assert response.json() == TOO_LARGE


def test_the_view_checks_the_size_without_the_middleware(
    event: Event, client: Client
) -> None:
    """The limit holds also when nothing stopped the body on its way."""
    with mock.patch.object(results_files, "MAX_FILE_BYTES", 10):
        response = _preview(client, event.public_code, b"x" * 11)

    assert response.status_code == 413
    assert response.json() == TOO_LARGE
