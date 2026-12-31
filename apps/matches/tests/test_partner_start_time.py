"""A partner gives a match's start time (#941, ADR 0179).

``played_at`` is optional on the single submission, each bulk item, the
bulk check, and the correction. OPEN stores the instant and the UTC offset
of the place, and no partner response shows either. Made-up data only.
"""

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.test import Client

from apps.matches.models import Match, MatchStatus
from apps.matches.submission_format import SubmittedMatchOut
from apps.matches.tests.test_partner_api import (
    MATCHES,
    PLAYED_ON,
    Scene,
    _headers,
    _scene,
)
from apps.matches.tests.test_partner_bulk_check import _bulk, _check
from apps.matches.tests.test_partner_match_changes import _correction, _patch
from apps.openapi.schema import render_schema

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

START = "2026-06-01T18:30-05:00"
STORED = (datetime(2026, 6, 1, 23, 30, tzinfo=UTC), -300)
NO_TIME = (None, None)

FORM_MESSAGE = (
    "Enter the start time as YYYY-MM-DDTHH:MM and the UTC offset, such as "
    "2026-06-01T18:30-05:00."
)
OFFSET_MESSAGE = (
    "Give the UTC offset where the match was played, such as -05:00, not Z."
)
DATE_MESSAGE = "The start time must be on the date played, in local time."

REFUSED = [
    pytest.param("June 1, 6:30 pm", "invalid_played_at", FORM_MESSAGE, id="form"),
    pytest.param(1_780_000_000, "invalid_played_at", FORM_MESSAGE, id="number"),
    pytest.param("", "invalid_played_at", FORM_MESSAGE, id="empty"),
    pytest.param(
        "2026-06-01T18:30", "utc_offset_required", OFFSET_MESSAGE, id="no-offset"
    ),
    pytest.param("2026-06-01T23:30Z", "utc_offset_required", OFFSET_MESSAGE, id="z"),
    # June 1 in UTC, and the evening of May 31 where it was played.
    pytest.param(
        "2026-05-31T20:00-05:00",
        "played_at_not_on_played_on",
        DATE_MESSAGE,
        id="other-date",
    ),
]


@pytest.fixture
def scene() -> Scene:
    return _scene()


def _stored(match: Match) -> tuple[datetime | None, int | None]:
    fresh = Match.objects.get(pk=match.pk)
    return fresh.played_at, fresh.played_at_utc_offset


def _submitted(scene: Scene, **overrides: Any) -> Match:
    response = scene.post(scene.payload(**overrides))
    assert response.status_code == 201, response.content
    return Match.objects.get(public_code=response.json()["code"])


def _corrected(scene: Scene, match: Match, **overrides: Any) -> Match:
    response = _patch(match.public_code, _correction(scene, **overrides), scene.token())
    assert response.status_code == 200, response.content
    return Match.objects.get(public_code=response.json()["code"])


def _error(response: "Response") -> dict[str, Any]:
    assert response.status_code == 422, response.content
    (item,) = response.json()["errors"]
    return {key: item[key] for key in ("field", "code", "message")}


# Submissions


@pytest.mark.parametrize(
    ("text", "stored"),
    [
        (START, STORED),
        (
            "2026-06-01T09:15:30+05:30",
            (datetime(2026, 6, 1, 3, 45, 30, tzinfo=UTC), 330),
        ),
        ("2026-06-01T12:00+00:00", (datetime(2026, 6, 1, 12, tzinfo=UTC), 0)),
        # The day before, and the day after, in UTC.
        ("2026-06-01T08:00+10:00", (datetime(2026, 5, 31, 22, tzinfo=UTC), 600)),
        ("2026-06-01T21:00-07:00", (datetime(2026, 6, 2, 4, tzinfo=UTC), -420)),
    ],
)
def test_a_start_time_is_stored_with_its_offset(
    scene: Scene, text: str, stored: tuple[datetime, int]
) -> None:
    match = _submitted(scene, played_at=text)

    assert _stored(match) == stored
    assert match.played_on == PLAYED_ON


@pytest.mark.parametrize("body", [{}, {"played_at": None}])
def test_a_match_with_no_start_time_is_recorded_without_one(
    scene: Scene, body: dict[str, Any]
) -> None:
    assert _stored(_submitted(scene, **body)) == NO_TIME


@pytest.mark.parametrize(("value", "code", "message"), REFUSED)
def test_a_refused_start_time_names_the_field(
    scene: Scene, value: object, code: str, message: str
) -> None:
    response = scene.post(scene.payload(played_at=value))

    assert _error(response) == {
        "field": "body.played_at",
        "code": code,
        "message": message,
    }
    assert not value or str(value) not in response.content.decode()
    assert not Match.objects.exists()


def test_a_bad_date_played_is_the_only_error(scene: Scene) -> None:
    response = scene.post(scene.payload(played_on="2026-06-31", played_at=START))

    assert _error(response)["field"] == "body.played_on"


@pytest.mark.parametrize("played_on", ["0001-01-01", "9999-12-31"])
def test_a_time_with_no_utc_date_is_a_422(scene: Scene, played_on: str) -> None:
    offset = "+05:00" if played_on.startswith("0") else "-05:00"
    hour = "00:00" if played_on.startswith("0") else "23:59"

    response = scene.post(
        scene.payload(played_on=played_on, played_at=f"{played_on}T{hour}{offset}")
    )

    assert response.status_code == 422
    assert "body.played_on" in [item["field"] for item in response.json()["errors"]]


# Bulk requests and their check


def test_each_bulk_item_gives_its_own_start_time(scene: Scene) -> None:
    timed = scene.payload(played_at=START)
    untimed = scene.payload()

    response = _bulk(scene, [timed, untimed])

    codes = {item["external_id"]: item["code"] for item in response.json()["succeeded"]}
    assert _stored(Match.objects.get(public_code=codes[timed["external_id"]])) == STORED
    assert (
        _stored(Match.objects.get(public_code=codes[untimed["external_id"]])) == NO_TIME
    )


@pytest.mark.parametrize(("value", "code", "message"), REFUSED)
def test_a_bulk_request_and_its_check_refuse_the_same_item(
    scene: Scene, value: object, code: str, message: str
) -> None:
    good = scene.payload(played_at=START)
    items = [good, scene.payload(played_at=value)]

    checked = _check(scene, items)
    assert not Match.objects.exists()
    sent = _bulk(scene, items)

    assert checked.status_code == sent.status_code == 200
    assert checked.json()["failed"] == sent.json()["failed"]
    (failure,) = sent.json()["failed"]
    (error,) = failure["errors"]
    assert (error["field"], error["code"], error["message"]) == (
        "body.matches.1.played_at",
        code,
        message,
    )
    assert [m["external_id"] for m in checked.json()["passed"]] == [good["external_id"]]
    assert Match.objects.get().external_id == good["external_id"]


# A start time never tells two matches apart


def test_a_repeated_external_id_adds_no_time_to_the_stored_match(scene: Scene) -> None:
    body = scene.payload()
    match = _submitted(scene, **body)

    response = scene.post({**body, "played_at": START})

    assert response.status_code == 409
    assert _stored(match) == NO_TIME


# Corrections


@pytest.mark.parametrize("body", [{}, {"played_at": None}])
def test_a_correction_keeps_the_time_while_the_date_stays(
    scene: Scene, body: dict[str, Any]
) -> None:
    match = _submitted(scene, played_at=START)

    assert _stored(_corrected(scene, match, **body)) == STORED


@pytest.mark.parametrize("body", [{}, {"played_at": None}])
def test_a_correction_that_changes_the_date_clears_the_time(
    scene: Scene, body: dict[str, Any]
) -> None:
    match = _submitted(scene, played_at=START)
    other_day = (PLAYED_ON - timedelta(days=1)).isoformat()

    corrected = _corrected(scene, match, played_on=other_day, **body)

    assert _stored(corrected) == NO_TIME


@pytest.mark.parametrize("first", [{}, {"played_at": START}])
def test_a_correction_replaces_the_time(scene: Scene, first: dict[str, Any]) -> None:
    match = _submitted(scene, **first)

    corrected = _corrected(scene, match, played_at="2026-06-01T10:00+02:00")

    assert _stored(corrected) == (datetime(2026, 6, 1, 8, tzinfo=UTC), 120)
    # The voided match is never edited.
    assert _stored(match) == (STORED if first else NO_TIME)


def test_a_correction_gives_a_new_date_and_its_time(scene: Scene) -> None:
    match = _submitted(scene, played_at=START)

    corrected = _corrected(
        scene, match, played_on="2026-05-31", played_at="2026-05-31T18:30-05:00"
    )

    assert _stored(corrected) == (datetime(2026, 5, 31, 23, 30, tzinfo=UTC), -300)


@pytest.mark.parametrize(("value", "code", "message"), REFUSED)
def test_a_correction_refuses_a_bad_start_time(
    scene: Scene, value: object, code: str, message: str
) -> None:
    match = _submitted(scene, played_at=START)

    response = _patch(
        match.public_code, _correction(scene, played_at=value), scene.token()
    )

    assert _error(response) == {
        "field": "body.played_at",
        "code": code,
        "message": message,
    }
    assert Match.objects.get().status == MatchStatus.CONFIRMED


# What a partner reads


def test_no_partner_response_shows_the_time(scene: Scene) -> None:
    raw = scene.token()
    body = scene.payload(played_at=START)
    submitted = scene.post(body, raw)
    code = submitted.json()["code"]
    corrected = _patch(code, _correction(scene), raw)
    later = scene.payload(played_at=START, games=[{"team_a": 11, "team_b": 2}])
    responses = [
        submitted,
        corrected,
        _check(scene, [later], raw),
        _bulk(scene, [later], raw),
        Client().get(f"{MATCHES}/{code}", headers=_headers(raw)),
        Client().get(MATCHES, headers=_headers(raw)),
    ]

    assert "played_at" not in SubmittedMatchOut.model_fields
    for response in responses:
        assert response.status_code in (200, 201), response.content
        text = response.content.decode()
        for part in ("played_at", "offset", "18:30", "23:30", "-05:00"):
            assert part not in text


# The document


@pytest.mark.parametrize("name", ["MatchSubmissionIn", "PartnerMatchCorrectionIn"])
def test_the_document_shows_text_and_not_a_date_time(name: str) -> None:
    # A client made from format: date-time writes Z and loses the offset.
    schemas = json.loads(render_schema())["components"]["schemas"]
    field = schemas[name]["properties"]["played_at"]

    assert {"type": "string"} in field["anyOf"]
    assert "date-time" not in json.dumps(field)
    assert START in field["description"]
    assert "played_at" not in schemas[name]["required"]
