"""A partner's correction and void bodies (#33). Made-up data only.

``PartnerMatchCorrectionIn`` is the submission format's match fields
without ``external_id``, ``event``, and ``club``, which a Correction keeps
(ADR 0013), plus an optional ``reason``. A team left out keeps the
stored match's team. ``PartnerMatchVoidIn`` holds only
the optional ``reason``. ``resolve_correction`` finds the players by the
submission's rules, for the stored match's Event.
"""

from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from apps.clubs.tests.factories import verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat
from apps.matches.services import MatchIssue, MatchValidationError, record_match
from apps.matches.submission_format import (
    UNKNOWN_PLAYER_MESSAGE,
    UNMAPPED_PLAYER_MESSAGE,
    PartnerMatchCorrectionIn,
    PartnerMatchVoidIn,
    resolve_correction,
)
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

PLAYED_ON = date(2026, 6, 1)


def test_the_correction_field_set_is_pinned() -> None:
    fields = set(PartnerMatchCorrectionIn.model_fields)

    assert fields == {
        "played_on",
        "played_at",
        "location",
        "format",
        "scoring_type",
        "best_of",
        "game_target",
        "win_by",
        "score_cap",
        "team_a",
        "team_b",
        "games",
        "event_label",
        "bracket_label",
        "reason",
    }
    for name in fields:
        for word in ("pay", "paid", "entitle", "member", "subscri", "name", "birth"):
            assert word not in name


def test_the_void_body_holds_only_an_optional_reason() -> None:
    assert set(PartnerMatchVoidIn.model_fields) == {"reason"}
    assert PartnerMatchVoidIn.model_validate({}).reason is None


@pytest.mark.parametrize("reason", ["", "  ", "bad\x00reason", "x" * 1001])
def test_a_blank_long_or_control_reason_is_refused(reason: str) -> None:
    with pytest.raises(ValidationError):
        PartnerMatchVoidIn.model_validate({"reason": reason})
    with pytest.raises(ValidationError):
        PartnerMatchCorrectionIn.model_validate(_body(reason=reason))


def _body(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "played_on": PLAYED_ON.isoformat(),
        "format": "singles",
        "team_a": [{"code": "P-made-up-a"}],
        "team_b": [{"code": "P-made-up-b"}],
        "games": [{"team_a": 11, "team_b": 7}],
    }
    values.update(overrides)
    return values


def test_left_out_optional_fields_are_none() -> None:
    body = PartnerMatchCorrectionIn.model_validate(_body())

    assert body.location is None
    assert body.scoring_type is None
    assert body.best_of is None
    assert body.game_target is None
    assert body.event_label is None
    assert body.bracket_label is None
    assert body.reason is None


def test_left_out_teams_are_none() -> None:
    body = _body()
    del body["team_a"]
    del body["team_b"]

    parsed = PartnerMatchCorrectionIn.model_validate(body)

    assert parsed.team_a is None
    assert parsed.team_b is None


@pytest.mark.parametrize("field", ["played_on", "format", "games"])
def test_the_result_is_required(field: str) -> None:
    body = _body()
    del body[field]

    with pytest.raises(ValidationError):
        PartnerMatchCorrectionIn.model_validate(body)


@pytest.mark.parametrize("field", ["location", "event_label", "bracket_label"])
def test_free_text_is_checked_like_the_submission(field: str) -> None:
    with pytest.raises(ValidationError):
        PartnerMatchCorrectionIn.model_validate(_body(**{field: "bad\x00text"}))


# Resolving the players


@pytest.fixture
def event() -> Event:
    made: Event = EventFactory.create(organizer=verified_organizer())
    return made


def _stored(event: Event, players: list[Player]) -> Match:
    application = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=event.organizer, application=application
    )
    return record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:],
        games=((11, 7),),
        played_on=PLAYED_ON,
        submitted_by_application=application,
        event=event,
    ).match


@pytest.mark.django_db
def test_players_resolve_by_code_and_through_the_events_organizer(
    event: Event,
) -> None:
    players = [PlayerFactory.create() for _ in range(3)]
    match = _stored(event, players[:2])
    asked: list[tuple[int | None, str]] = []

    def resolver(organizer_id: int | None, platform_player_id: str) -> Player | None:
        asked.append((organizer_id, platform_player_id))
        return players[2]

    body = PartnerMatchCorrectionIn.model_validate(
        _body(
            team_a=[{"code": players[0].public_code}],
            team_b=[{"platform_player_id": "made-up-platform-1"}],
        )
    )

    resolved = resolve_correction(body, match, resolve_platform_player=resolver)

    assert resolved.event == event
    assert resolved.club is None
    assert resolved.team_a == (players[0],)
    assert resolved.team_b == (players[2],)
    assert asked == [(event.organizer_id, "made-up-platform-1")]


@pytest.mark.django_db
def test_unknown_and_unmapped_players_get_fixed_text_issues(event: Event) -> None:
    players = [PlayerFactory.create() for _ in range(2)]
    match = _stored(event, players)
    body = PartnerMatchCorrectionIn.model_validate(
        _body(
            team_a=[{"code": "not-a-code"}],
            team_b=[{"platform_player_id": "made-up-platform-2"}],
        )
    )

    with pytest.raises(MatchValidationError) as caught:
        resolve_correction(body, match)

    assert list(caught.value.issues) == [
        MatchIssue("team_a.0", "unknown_player", UNKNOWN_PLAYER_MESSAGE),
        MatchIssue("team_b.0", "unmapped_player", UNMAPPED_PLAYER_MESSAGE),
    ]
