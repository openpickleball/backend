"""The worked direct match in the partner docs works as written (#561).

``docs/partners/match-payload.md`` shows a request and its answer for a
match with no Event. The request parses as the open submission format and,
with two real OPEN Codes in place of the made-up ones, records a pending
direct match through the API. The answer shows every field the API
returns, with the values this request gives. Made-up data only.
"""

import json
import re
import secrets
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import (
    ClubFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.matches.models import Match, MatchStatus
from apps.matches.submission_format import MatchSubmissionIn, SubmittedMatchOut
from apps.matches.tests.factories import direct_application
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.platform_links.services import confirm_link, create_link
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

DOC = settings.BASE_DIR / "docs" / "partners" / "match-payload.md"
HEADING = "### A worked example"
MATCHES = "/api/v1/partner/matches"
PLATFORM_ID = "made-up-organizer-7743"


def _examples() -> list[dict[str, Any]]:
    """The worked example's JSON blocks, in order: request, then answer."""
    text = DOC.read_text(encoding="utf-8")
    assert HEADING in text
    section = text.split(HEADING, 1)[1].split("\n#", 1)[0]
    return [
        json.loads(block) for block in re.findall(r"```json\n(.*?)```", section, re.S)
    ]


def _with_real_codes(body: dict[str, Any]) -> tuple[dict[str, Any], list[Player]]:
    players = [PlayerFactory.create(), PlayerFactory.create()]
    team_a, team_b = ([{"code": player.public_code}] for player in players)
    return {**body, "team_a": team_a, "team_b": team_b}, players


def _post(application: PartnerApplication, path: str, body: dict[str, Any]) -> Any:
    raw = secrets.token_urlsafe(32)
    token = get_access_token_model()(
        application=application,
        scope="matches:read matches:write",
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return Client().post(
        path,
        body,
        content_type="application/json",
        headers={"Authorization": f"Bearer {raw}"},
    )


def test_the_request_is_a_direct_match_in_the_open_format() -> None:
    request, _answer = _examples()

    parsed = MatchSubmissionIn.model_validate(request)

    assert "event" not in request
    assert parsed.event is None
    assert parsed.match_type is not None
    assert set(request) <= set(MatchSubmissionIn.model_fields)


@pytest.mark.django_db
def test_the_request_records_a_match_and_gets_the_documented_answer() -> None:
    request, answer = _examples()
    body, players = _with_real_codes(request)

    response = _post(direct_application(), MATCHES, body)

    assert response.status_code == 201, response.json()
    data = response.json()
    match = Match.objects.get(public_code=data["code"])
    assert match.event_id is None
    assert match.status == MatchStatus.PENDING
    assert set(answer) == set(SubmittedMatchOut.model_fields)
    # The codes and the time are this run's own; the rest is as documented.
    for name in ("code", "created_at", "team_a", "team_b"):
        del data[name], answer[name]
    assert data == answer
    assert len(players) == 2


@pytest.mark.django_db
def test_the_check_tells_an_app_without_the_approval() -> None:
    """The docs say ``forbidden`` from the bulk check means no approval."""
    request, _answer = _examples()
    body, _players = _with_real_codes(request)
    check = f"{MATCHES}/bulk/check"

    refused = _post(approved_application(), check, {"matches": [body]})
    passed = _post(direct_application(), check, {"matches": [body]})

    assert [item["code"] for item in refused.json()["failed"]] == ["forbidden"]
    assert passed.json()["passed"] == [{"external_id": request["external_id"]}]
    assert not Match.objects.exists()


def _refusal(response: Any) -> tuple[int, str, list[tuple[str, str]]]:
    data = response.json()
    errors = [(item["field"], item["code"]) for item in data["errors"]]
    return response.status_code, data["code"], errors


def _forgotten_event() -> tuple[dict[str, Any], list[Player]]:
    """The example as an Event match whose ``event`` was left out."""
    request, _answer = _examples()
    body, players = _with_real_codes(request)
    del body["match_type"]
    return body, players


@pytest.mark.django_db
def test_a_forgotten_event_without_the_approval_is_forbidden() -> None:
    body, _players = _forgotten_event()

    response = _post(approved_application(), MATCHES, body)

    assert _refusal(response) == (403, "forbidden", [])


@pytest.mark.django_db
def test_a_forgotten_event_with_a_club_is_forbidden_even_with_the_approval() -> None:
    body, _players = _forgotten_event()
    body["club"] = ClubFactory.create().public_code

    response = _post(direct_application(), MATCHES, body)

    assert _refusal(response) == (403, "forbidden", [])


@pytest.mark.django_db
def test_a_forgotten_event_with_an_organizers_id_names_the_player_only() -> None:
    """The players are looked up before ``match_type`` is checked."""
    body, players = _forgotten_event()
    application = direct_application()
    organizer = verified_organizer()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )
    member = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    for step in (create_link, confirm_link):
        step(
            member,
            organizer.pk,
            client_id=application.client_id,
            platform_player_id=PLATFORM_ID,
            player_code=players[1].public_code,
        )
    body["team_b"] = [{"platform_player_id": PLATFORM_ID}]

    response = _post(application, MATCHES, body)

    assert _refusal(response) == (
        422,
        "validation_error",
        [("body.team_b.0", "unmapped_player")],
    )


@pytest.mark.django_db
def test_a_forgotten_event_with_every_player_found_asks_for_a_match_type() -> None:
    body, _players = _forgotten_event()

    response = _post(direct_application(), MATCHES, body)

    assert _refusal(response) == (
        422,
        "validation_error",
        [("body.match_type", "match_type_required")],
    )


@pytest.mark.django_db
def test_the_same_request_again_names_the_external_id() -> None:
    request, _answer = _examples()
    body, _players = _with_real_codes(request)
    application = direct_application()
    assert _post(application, MATCHES, body).status_code == 201

    response = _post(application, MATCHES, body)

    assert _refusal(response) == (
        409,
        "duplicate_match",
        [("external_id", "duplicate_external_id")],
    )
