"""The structured verification request form (#372, ADR 0064).

``POST /api/v1/organizer/organizers/{code}/verification-request`` takes
the form and no statement. Every 422 has fixed text that never repeats
the submitted value. ``request_verification`` checks the event links and
the attestations again, so no caller can skip them. The answer and the
create event hold the Organizer's OPEN Code only. Made-up data only.
"""

import json
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import (
    MemberRole,
    Organizer,
    OrganizerVerificationRequest,
    SubmissionMethod,
)
from apps.clubs.self_service import (
    InvalidRequestForm,
    NotFound,
    UnknownClub,
    VerificationRequestForm,
    request_verification,
)
from apps.clubs.tests.factories import (
    ClubFactory,
    OrganizerFactory,
    OrganizerMemberFactory,
)
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.api import PublicCodePath
from apps.public_ids.codes import CodeType

pytestmark = pytest.mark.django_db

BASE = "/api/v1/organizer"
WEBSITE = "https://example.com/made-up-ladder"
LINK = "https://example.com/made-up-ladder/spring"
NOTE = "Made-up weekly ladder.\nTuesdays\tand Thursdays."
UNKNOWN_CLUB = "Choose an existing club."


def _account() -> User:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    enroll_totp(account)
    PlayerFactory.create(account=account)
    return account


def _admin_of(organizer: Organizer) -> User:
    account = _account()
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )
    return account


def _body(**changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "website": WEBSITE,
        "event_links": [LINK],
        "events_per_month": 4,
        "matches_per_month": 60,
        "submission_method": "csv",
        "clubs": [],
        "note": NOTE,
        "attests_honest_results": True,
        "attests_no_players_under_13": True,
        "attests_void_and_unverify": True,
    }
    for key, value in changes.items():
        if value is ...:
            body.pop(key, None)
        else:
            body[key] = value
    return body


def _post(account: User, organizer: Organizer, body: object) -> Any:
    client = Client()
    client.force_login(account)
    return client.post(
        f"{BASE}/organizers/{organizer.public_code}/verification-request",
        data=json.dumps(body),
        content_type="application/json",
    )


def _errors(response: Any) -> dict[str, str]:
    assert response.status_code == 422, response.content
    return {item["field"]: item["message"] for item in response.json()["errors"]}


def _form(**changes: Any) -> VerificationRequestForm:
    fields: dict[str, Any] = {
        "event_links": (LINK,),
        "events_per_month": 4,
        "matches_per_month": 60,
        "submission_method": SubmissionMethod.CSV,
        "attests_honest_results": True,
        "attests_no_players_under_13": True,
        "attests_void_and_unverify": True,
    }
    fields.update(changes)
    return VerificationRequestForm(**fields)


# The API


def test_a_full_form_is_stored_and_answers_with_the_code_only() -> None:
    organizer = OrganizerFactory.create()
    admin = _admin_of(organizer)
    first, second = ClubFactory.create_batch(2)

    response = _post(
        admin,
        organizer,
        _body(
            event_links=[LINK, " https://example.com/made-up-ladder/fall "],
            submission_method="platform",
            platform_name=" Made-up Bracket App ",
            clubs=[second.public_code.lower(), first.public_code],
            website="",
        ),
    )

    assert response.status_code == 201
    assert set(response.json()) == {"organizer", "created_at"}
    assert response.json()["organizer"] == organizer.public_code
    request = OrganizerVerificationRequest.objects.get()
    assert request.website == ""
    assert request.event_links == [LINK, "https://example.com/made-up-ladder/fall"]
    assert request.events_per_month == 4
    assert request.matches_per_month == 60
    assert request.submission_method == SubmissionMethod.PLATFORM
    assert request.platform_name == "Made-up Bracket App"
    assert request.club_codes == [second.public_code, first.public_code]
    assert request.note == NOTE.strip()
    assert request.attests_honest_results
    assert request.attests_no_players_under_13
    assert request.attests_void_and_unverify
    assert request.statement == ""
    [event] = AuditEvent.objects.filter(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CREATE
    )
    assert event.after == {"organizer": organizer.public_code}


def test_the_website_note_and_clubs_are_optional() -> None:
    organizer = OrganizerFactory.create()

    response = _post(
        _admin_of(organizer),
        organizer,
        _body(website=..., note=..., clubs=..., platform_name=...),
    )

    assert response.status_code == 201
    request = OrganizerVerificationRequest.objects.get()
    assert (request.website, request.note) == ("", "")
    assert request.club_codes == []


def test_a_statement_is_refused() -> None:
    organizer = OrganizerFactory.create()

    response = _post(_admin_of(organizer), organizer, _body(statement="Made-up."))

    assert "body.statement" in _errors(response)
    assert not OrganizerVerificationRequest.objects.exists()


BAD_LINK = "Give an https link of at most 2000 characters."


@pytest.mark.parametrize(
    ("changes", "field", "message"),
    [
        ({"event_links": []}, "event_links", "Give 1 to 5 event listing links."),
        (
            {"event_links": [LINK] * 6},
            "event_links",
            "Give 1 to 5 event listing links.",
        ),
        (
            {"event_links": "nope-MARKER"},
            "event_links",
            "Give 1 to 5 event listing links.",
        ),
        ({"event_links": ["http://example.com/MARKER"]}, "event_links", BAD_LINK),
        ({"event_links": ["https://"]}, "event_links", BAD_LINK),
        ({"event_links": ["MARKER"]}, "event_links", BAD_LINK),
        ({"event_links": [7]}, "event_links", BAD_LINK),
        (
            {"event_links": ["https://user:MARKER@example.com/x"]},
            "event_links",
            BAD_LINK,
        ),
        (
            {"event_links": ["https://example.com/" + "x" * 2000]},
            "event_links",
            BAD_LINK,
        ),
        ({"website": "ftp://example.com/MARKER"}, "website", BAD_LINK),
        ({"website": "https://exa mple.com/MARKER"}, "website", BAD_LINK),
        (
            {"events_per_month": -1},
            "events_per_month",
            "Give a whole number from 0 to 1000.",
        ),
        (
            {"events_per_month": 1001},
            "events_per_month",
            "Give a whole number from 0 to 1000.",
        ),
        (
            {"events_per_month": True},
            "events_per_month",
            "Give a whole number from 0 to 1000.",
        ),
        (
            {"events_per_month": "4"},
            "events_per_month",
            "Give a whole number from 0 to 1000.",
        ),
        (
            {"events_per_month": 2.5},
            "events_per_month",
            "Give a whole number from 0 to 1000.",
        ),
        (
            {"matches_per_month": 100001},
            "matches_per_month",
            "Give a whole number from 0 to 100000.",
        ),
        (
            {"submission_method": "fax-MARKER"},
            "submission_method",
            "Choose csv, platform, or own_integration.",
        ),
        (
            {"submission_method": "platform"},
            "platform_name",
            "Name the platform you will submit through.",
        ),
        (
            {"submission_method": "platform", "platform_name": "  "},
            "platform_name",
            "Name the platform you will submit through.",
        ),
        (
            {"submission_method": "platform", "platform_name": "x" * 101},
            "platform_name",
            "Keep the platform name to 100 characters or fewer.",
        ),
        (
            {"submission_method": "platform", "platform_name": "Made-up\x00MARKER"},
            "platform_name",
            "Remove control or invalid characters.",
        ),
        (
            {"submission_method": "csv", "platform_name": "Made-up MARKER App"},
            "platform_name",
            "Name a platform only when you submit through one.",
        ),
        ({"note": "x" * 1001}, "note", "Keep the note to 1000 characters or fewer."),
        (
            {"note": "Made-up\x07MARKER"},
            "note",
            "Remove control or invalid characters.",
        ),
        ({"clubs": "C-MARKER"}, "clubs", "Give the clubs as a list of club codes."),
        ({"clubs": ["MARKER"]}, "clubs", UNKNOWN_CLUB),
        ({"clubs": [7]}, "clubs", UNKNOWN_CLUB),
    ],
)
def test_a_bad_field_is_422_with_fixed_text(
    changes: dict[str, Any], field: str, message: str
) -> None:
    organizer = OrganizerFactory.create()

    response = _post(_admin_of(organizer), organizer, _body(**changes))

    errors = _errors(response)
    assert errors[f"body.{field}"] == message
    assert "MARKER" not in response.content.decode()
    assert not OrganizerVerificationRequest.objects.exists()


@pytest.mark.parametrize(
    "name",
    [
        "attests_honest_results",
        "attests_no_players_under_13",
        "attests_void_and_unverify",
    ],
)
@pytest.mark.parametrize("value", [False, "true", 1, None, ...])
def test_each_attestation_must_be_true(name: str, value: object) -> None:
    organizer = OrganizerFactory.create()

    response = _post(_admin_of(organizer), organizer, _body(**{name: value}))

    errors = _errors(response)
    assert f"body.{name}" in errors
    assert not OrganizerVerificationRequest.objects.exists()


@pytest.mark.parametrize("value", ["fax-MARKER", 70707])
def test_a_bad_submission_method_is_invalid_choice(value: object) -> None:
    organizer = OrganizerFactory.create()

    response = _post(_admin_of(organizer), organizer, _body(submission_method=value))

    assert response.status_code == 422
    assert response.json()["errors"] == [
        {
            "field": "body.submission_method",
            "code": "invalid_choice",
            "message": "Choose csv, platform, or own_integration.",
        }
    ]
    assert str(value) not in response.content.decode()
    assert not OrganizerVerificationRequest.objects.exists()


def test_missing_event_links_is_422() -> None:
    organizer = OrganizerFactory.create()

    response = _post(_admin_of(organizer), organizer, _body(event_links=...))

    assert "body.event_links" in _errors(response)


def test_too_many_clubs_is_422() -> None:
    organizer = OrganizerFactory.create()
    codes = [club.public_code for club in ClubFactory.create_batch(21)]

    response = _post(_admin_of(organizer), organizer, _body(clubs=codes))

    assert _errors(response) == {"body.clubs": "Name at most 20 clubs."}


def test_a_club_named_twice_is_422() -> None:
    organizer = OrganizerFactory.create()
    club = ClubFactory.create()

    response = _post(
        _admin_of(organizer),
        organizer,
        _body(clubs=[club.public_code, club.public_code.lower()]),
    )

    assert _errors(response) == {"body.clubs": "Name each club once."}


def test_an_unknown_club_is_422_on_clubs_without_the_code() -> None:
    organizer = OrganizerFactory.create()
    unknown = PublicCodePath(CodeType.CLUB).example

    response = _post(
        _admin_of(organizer),
        organizer,
        _body(clubs=[ClubFactory.create().public_code, unknown]),
    )

    assert _errors(response) == {"body.clubs": UNKNOWN_CLUB}
    assert unknown not in response.content.decode()
    assert not OrganizerVerificationRequest.objects.exists()


def test_an_unknown_club_is_422_before_the_organizer_lookup() -> None:
    unknown = PublicCodePath(CodeType.CLUB).example
    stranger = _account()

    response = _post(stranger, OrganizerFactory.create(), _body(clubs=[unknown]))

    assert _errors(response) == {"body.clubs": UNKNOWN_CLUB}


def test_a_non_member_with_a_valid_form_gets_404() -> None:
    response = _post(_account(), OrganizerFactory.create(), _body())

    assert response.status_code == 404


# The service


def test_the_service_refuses_a_form_with_no_event_link() -> None:
    organizer = OrganizerFactory.create()
    admin = _admin_of(organizer)

    with pytest.raises(InvalidRequestForm, match="event listing"):
        request_verification(organizer.pk, actor=admin, form=_form(event_links=()))

    assert not OrganizerVerificationRequest.objects.exists()
    assert not AuditEvent.objects.exists()


@pytest.mark.parametrize(
    "name",
    [
        "attests_honest_results",
        "attests_no_players_under_13",
        "attests_void_and_unverify",
    ],
)
def test_the_service_refuses_a_false_attestation(name: str) -> None:
    organizer = OrganizerFactory.create()
    admin = _admin_of(organizer)

    with pytest.raises(InvalidRequestForm, match="attestation"):
        request_verification(organizer.pk, actor=admin, form=_form(**{name: False}))

    assert not OrganizerVerificationRequest.objects.exists()


def test_the_service_refuses_a_link_that_is_not_https() -> None:
    organizer = OrganizerFactory.create()
    admin = _admin_of(organizer)

    with pytest.raises(InvalidRequestForm):
        request_verification(
            organizer.pk,
            actor=admin,
            form=_form(event_links=("http://example.com/made-up",)),
        )


def test_the_service_refuses_an_unknown_club() -> None:
    organizer = OrganizerFactory.create()
    admin = _admin_of(organizer)

    with pytest.raises(UnknownClub):
        request_verification(
            organizer.pk,
            actor=admin,
            form=_form(club_codes=(PublicCodePath(CodeType.CLUB).example,)),
        )


def test_the_service_refuses_a_non_admin_as_not_found() -> None:
    organizer = OrganizerFactory.create()
    manager = _account()
    OrganizerMemberFactory.create(organizer=organizer, account=manager)

    with pytest.raises(NotFound):
        request_verification(organizer.pk, actor=manager, form=_form())


def test_the_service_stores_named_clubs() -> None:
    organizer = OrganizerFactory.create()
    admin = _admin_of(organizer)
    club = ClubFactory.create()

    made = request_verification(
        organizer.pk, actor=admin, form=_form(club_codes=(club.public_code,))
    )

    assert made.club_codes == [club.public_code]
