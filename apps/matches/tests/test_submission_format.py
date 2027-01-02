"""The open submission format, version 1 (#80). Made-up data only.

One documented schema for every partner path: the single endpoint (#32),
the bulk endpoint (#72), and the CSV upload (#71) all record through
``record_match()``, so they share its fields and validation.
"""

from datetime import date
from typing import Any

import pytest
from faker import Faker
from pydantic import ValidationError

from apps.clubs.models import Organizer
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubOrganizerGrantFactory,
    verified_organizer,
)
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    BestOf,
    GameTarget,
    Match,
    MatchFormat,
    MatchStatus,
    MatchType,
    ScoringType,
    SubmissionBatch,
    Team,
)
from apps.matches.permissions import MatchPermissionDenied
from apps.matches.services import (
    DuplicateKind,
    DuplicateMatchError,
    MatchIssue,
    MatchValidationError,
    record_match,
)
from apps.matches.submission_format import (
    SUBMISSION_FORMAT_VERSION,
    MatchSubmissionIn,
    PlayerRefIn,
    PlayerRefOut,
    ResolvedSubmission,
    SubmissionFailureOut,
    SubmittedMatchOut,
    located,
    record_submission,
    resolve_submission,
    submitted_match_out,
)
from apps.matches.tests.factories import confirmed_by_duplicate
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approved_application,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from config.api import api

pytestmark = pytest.mark.django_db

_faker = Faker()
PLAYED_ON = date(2026, 6, 1)


def _platform_id() -> str:
    return f"plat-{_faker.uuid4()}"


def _external_id() -> str:
    return f"match-{_faker.uuid4()}"


def _payload(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "external_id": _external_id(),
        "event": "E-00000000",
        "played_on": PLAYED_ON.isoformat(),
        "format": "singles",
        "team_a": [{"platform_player_id": _platform_id()}],
        "team_b": [{"platform_player_id": _platform_id()}],
        "games": [{"team_a": 11, "team_b": 7}],
    }
    values.update(overrides)
    return values


def _messages(error: ValidationError) -> list[str]:
    return [str(item["msg"]) for item in error.errors()]


# Parsing the schema


def test_singles_and_doubles_parse_with_both_kinds_of_reference() -> None:
    singles = MatchSubmissionIn.model_validate(_payload())
    doubles = MatchSubmissionIn.model_validate(
        _payload(
            format="doubles",
            team_a=[{"code": "P-00000000"}, {"platform_player_id": _platform_id()}],
            team_b=[
                {"platform_player_id": _platform_id()},
                {"platform_player_id": _platform_id()},
            ],
        )
    )

    assert singles.format == MatchFormat.SINGLES
    assert doubles.format == MatchFormat.DOUBLES
    assert doubles.team_a[0].code == "P-00000000"
    assert doubles.team_a[0].platform_player_id is None


@pytest.mark.parametrize("count", [1, 2, 3, 4, 5])
def test_one_to_five_games_parse(count: int) -> None:
    games = [{"team_a": 11, "team_b": 5}] * count

    assert len(MatchSubmissionIn.model_validate(_payload(games=games)).games) == count


def test_more_games_than_the_cap_are_refused_at_the_schema() -> None:
    with pytest.raises(ValidationError):
        MatchSubmissionIn.model_validate(
            _payload(games=[{"team_a": 11, "team_b": 5}] * 21)
        )


@pytest.mark.parametrize("best_of", [1, 3, 5])
def test_best_of_one_three_five_parse(best_of: int) -> None:
    assert (
        MatchSubmissionIn.model_validate(_payload(best_of=best_of)).best_of == best_of
    )


@pytest.mark.parametrize("best_of", [0, 2, 4, 7])
def test_other_best_of_values_are_refused(best_of: int) -> None:
    with pytest.raises(ValidationError):
        MatchSubmissionIn.model_validate(_payload(best_of=best_of))


@pytest.mark.parametrize("scoring_type", ["side_out", "rally"])
def test_side_out_and_rally_parse(scoring_type: str) -> None:
    parsed = MatchSubmissionIn.model_validate(_payload(scoring_type=scoring_type))

    assert parsed.scoring_type == scoring_type


def test_another_scoring_type_is_refused() -> None:
    with pytest.raises(ValidationError):
        MatchSubmissionIn.model_validate(_payload(scoring_type="golden"))


@pytest.mark.parametrize("target", [11, 15, 21])
def test_game_targets_parse(target: int) -> None:
    parsed = MatchSubmissionIn.model_validate(_payload(game_target=target))

    assert parsed.game_target == target


@pytest.mark.parametrize("target", [9, 25])
def test_other_game_targets_are_refused(target: int) -> None:
    with pytest.raises(ValidationError):
        MatchSubmissionIn.model_validate(_payload(game_target=target))


def test_left_out_settings_are_none_in_the_schema() -> None:
    parsed = MatchSubmissionIn.model_validate(_payload())

    assert parsed.scoring_type is None
    assert parsed.game_target is None
    assert parsed.best_of is None
    assert parsed.club is None
    assert (parsed.location, parsed.event_label, parsed.bracket_label) == ("", "", "")


def test_unknown_keys_are_ignored() -> None:
    parsed = MatchSubmissionIn.model_validate(_payload(court_number=4))

    assert "court_number" not in parsed.model_dump()


@pytest.mark.parametrize(
    "reference",
    [
        {"code": "P-SECRET01", "platform_player_id": "secret-player-17"},
        {},
        {"code": None, "platform_player_id": None},
    ],
)
def test_a_player_reference_needs_exactly_one_kind(reference: dict[str, Any]) -> None:
    with pytest.raises(ValidationError) as caught:
        PlayerRefIn.model_validate(reference)

    assert [item["type"] for item in caught.value.errors()] == ["player_reference"]
    for message in _messages(caught.value):
        assert "SECRET" not in message
        assert "secret" not in message


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        " secret-id",
        "secret-id\t",
        "secret\x00id",
        "secret\u0085id",
        "s" * 129,
    ],
)
def test_a_bad_external_id_is_refused_without_repeating_it(value: str) -> None:
    with pytest.raises(ValidationError) as caught:
        MatchSubmissionIn.model_validate(_payload(external_id=value))

    for message in _messages(caught.value):
        assert value.strip() == "" or value.strip() not in message
        assert "secret" not in message
        assert "sss" not in message


def test_an_external_id_at_the_limit_parses() -> None:
    value = "x" * 128

    assert (
        MatchSubmissionIn.model_validate(_payload(external_id=value)).external_id
        == value
    )


@pytest.mark.parametrize("value", ["", " secret", "secret\x07", "s" * 129])
def test_a_bad_platform_player_id_is_refused_without_repeating_it(value: str) -> None:
    with pytest.raises(ValidationError) as caught:
        PlayerRefIn.model_validate({"platform_player_id": value})

    for message in _messages(caught.value):
        assert "secret" not in message
        assert "sss" not in message


@pytest.mark.parametrize("field", ["location", "event_label", "bracket_label"])
def test_long_or_control_text_is_refused(field: str) -> None:
    with pytest.raises(ValidationError) as long:
        MatchSubmissionIn.model_validate(_payload(**{field: "s" * 201}))
    with pytest.raises(ValidationError) as control:
        MatchSubmissionIn.model_validate(_payload(**{field: "secret\x00"}))

    for message in [*_messages(long.value), *_messages(control.value)]:
        assert "sss" not in message
        assert "secret" not in message
    assert MatchSubmissionIn.model_validate(_payload(**{field: "s" * 200}))


def test_the_submission_field_set_is_pinned() -> None:
    fields = set(MatchSubmissionIn.model_fields)

    assert fields == {
        "external_id",
        "event",
        "club",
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
        "match_type",
    }
    assert set(PlayerRefIn.model_fields) == {"code", "platform_player_id"}
    for name in fields | set(PlayerRefIn.model_fields):
        for word in ("pay", "paid", "entitle", "member", "subscri", "name", "birth"):
            assert word not in name


def test_the_format_version_is_one() -> None:
    assert SUBMISSION_FORMAT_VERSION == 1


# Resolving references


@pytest.fixture
def organizer() -> Organizer:
    return verified_organizer()


@pytest.fixture
def event(organizer: Organizer) -> Event:
    made: Event = EventFactory.create(organizer=organizer)
    return made


@pytest.fixture
def application(organizer: Organizer) -> PartnerApplication:
    return approved_application(organizer=organizer)


def _players(count: int) -> list[Player]:
    return [PlayerFactory.create() for _ in range(count)]


def _code_refs(players: list[Player]) -> list[dict[str, str]]:
    return [{"code": player.public_code} for player in players]


def test_open_codes_resolve_in_order(event: Event) -> None:
    a1, a2, b1, b2 = _players(4)
    submission = MatchSubmissionIn.model_validate(
        _payload(
            event=event.public_code.lower(),
            format="doubles",
            team_a=_code_refs([a1, a2]),
            team_b=_code_refs([b1, b2]),
        )
    )

    resolved = resolve_submission(submission)

    assert resolved == ResolvedSubmission(
        event=event, club=None, team_a=(a1, a2), team_b=(b1, b2)
    )


def test_a_platform_id_resolves_through_the_given_resolver(event: Event) -> None:
    a, b = _players(2)
    mapped = {"plat-a": a, "plat-b": b}
    submission = MatchSubmissionIn.model_validate(
        _payload(
            event=event.public_code,
            team_a=[{"platform_player_id": "plat-a"}],
            team_b=[{"platform_player_id": "plat-b"}],
        )
    )

    seen: list[int | None] = []

    def resolve(organizer_id: int | None, raw: str) -> Player | None:
        seen.append(organizer_id)
        return mapped.get(raw)

    resolved = resolve_submission(submission, resolve_platform_player=resolve)

    assert (resolved.team_a, resolved.team_b) == ((a,), (b,))
    # The resolver gets the Event's own Organizer, never one a caller picks.
    assert seen == [event.organizer_id, event.organizer_id]


def test_every_unresolved_reference_is_reported_at_once(organizer: Organizer) -> None:
    inactive, mapped_inactive = _players(2)
    for player in (inactive, mapped_inactive):
        player.account.is_active = False
        player.account.save(update_fields=["is_active"])
    submission = MatchSubmissionIn.model_validate(
        _payload(
            event="E-SECRET99",
            club="C-SECRET99",
            format="doubles",
            team_a=[{"code": "P-SECRET99"}, {"code": inactive.public_code}],
            team_b=[
                {"platform_player_id": "secret-unmapped"},
                {"platform_player_id": "secret-mapped"},
            ],
        )
    )

    with pytest.raises(MatchValidationError) as caught:
        resolve_submission(
            submission,
            resolve_platform_player=lambda _organizer, raw: (
                mapped_inactive if raw == "secret-mapped" else None
            ),
        )

    issues = caught.value.issues
    assert [(issue.field, issue.code) for issue in issues] == [
        ("event", "unknown_event"),
        ("club", "unknown_club"),
        ("team_a.0", "unknown_player"),
        ("team_a.1", "unknown_player"),
    ]
    for issue in issues:
        assert "SECRET" not in issue.message
        assert "secret" not in issue.message
        assert inactive.public_code not in issue.message


def test_a_platform_id_linked_to_an_inactive_account_is_unmapped(
    event: Event,
) -> None:
    (closed,) = _players(1)
    closed.account.is_active = False
    closed.account.save(update_fields=["is_active"])
    submission = MatchSubmissionIn.model_validate(
        _payload(
            event=event.public_code,
            team_a=[{"platform_player_id": "plat-closed"}],
            team_b=[{"platform_player_id": "plat-none"}],
        )
    )

    with pytest.raises(MatchValidationError) as caught:
        resolve_submission(
            submission,
            resolve_platform_player=lambda _organizer, raw: (
                closed if raw == "plat-closed" else None
            ),
        )

    assert [(issue.field, issue.code) for issue in caught.value.issues] == [
        ("team_a.0", "unmapped_player"),
        ("team_b.0", "unmapped_player"),
    ]


def test_an_unknown_event_looks_up_no_platform_id() -> None:
    called: list[str] = []

    def resolve(organizer_id: int | None, raw: str) -> Player | None:
        called.append(raw)
        return None

    submission = MatchSubmissionIn.model_validate(
        _payload(
            event="E-SECRET99",
            team_a=[{"platform_player_id": "plat-a"}],
            team_b=[{"platform_player_id": "plat-b"}],
        )
    )

    with pytest.raises(MatchValidationError) as caught:
        resolve_submission(submission, resolve_platform_player=resolve)

    assert called == []
    assert [(issue.field, issue.code) for issue in caught.value.issues] == [
        ("event", "unknown_event")
    ]


def test_the_default_resolver_maps_no_platform_id(event: Event) -> None:
    submission = MatchSubmissionIn.model_validate(_payload(event=event.public_code))

    with pytest.raises(MatchValidationError) as caught:
        resolve_submission(submission)

    assert {issue.code for issue in caught.value.issues} == {"unmapped_player"}


def test_a_known_club_resolves(event: Event) -> None:
    club = ClubFactory.create()
    a, b = _players(2)
    submission = MatchSubmissionIn.model_validate(
        _payload(
            event=event.public_code,
            club=club.public_code,
            team_a=_code_refs([a]),
            team_b=_code_refs([b]),
        )
    )

    assert resolve_submission(submission).club == club


def test_located_puts_every_field_under_the_prefix() -> None:
    error = MatchValidationError(
        [
            MatchIssue("team_a.0", "unknown_player", "x"),
            MatchIssue("games", "no_games", "y"),
        ]
    )

    moved = located(error, "body")

    assert [issue.field for issue in moved.issues] == ["body.team_a.0", "body.games"]
    assert [issue.message for issue in moved.issues] == ["x", "y"]


# Recording


def _resolved_payload(
    event: Event, players: list[Player], **overrides: Any
) -> tuple[MatchSubmissionIn, ResolvedSubmission]:
    half = len(players) // 2
    submission = MatchSubmissionIn.model_validate(
        _payload(
            event=event.public_code,
            format="doubles" if half == 2 else "singles",
            team_a=_code_refs(players[:half]),
            team_b=_code_refs(players[half:]),
            **overrides,
        )
    )
    return submission, resolve_submission(submission)


def test_a_doubles_payload_is_recorded_with_every_field(
    organizer: Organizer, event: Event, application: PartnerApplication
) -> None:
    club = ClubFactory.create()
    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    players = _players(4)
    submission, resolved = _resolved_payload(
        event,
        players,
        club=club.public_code,
        best_of=3,
        scoring_type="rally",
        game_target=15,
        games=[
            {"team_a": 15, "team_b": 10},
            {"team_a": 12, "team_b": 15},
            {"team_a": 15, "team_b": 9},
        ],
        location="Made-up Park, court 2",
        event_label="Spring league",
        bracket_label="Division B",
    )

    recorded = record_submission(
        submission, resolved, submitted_by_application=application
    )

    match = Match.objects.get(pk=recorded.match.pk)
    assert recorded.created
    assert match.submitted_by_application == application
    assert match.external_id == submission.external_id
    assert match.status == MatchStatus.CONFIRMED
    assert match.event == event
    assert match.club == club
    assert match.format == MatchFormat.DOUBLES
    assert match.best_of == BestOf.THREE
    assert match.scoring_type == ScoringType.RALLY
    assert match.game_target == GameTarget.FIFTEEN
    assert match.played_on == PLAYED_ON
    assert match.location == "Made-up Park, court 2"
    assert match.event_label == "Spring league"
    assert match.bracket_label == "Division B"
    assert [
        (g.team_a_score, g.team_b_score) for g in match.games.order_by("game_number")
    ] == [(15, 10), (12, 15), (15, 9)]
    teams = {
        team: [p.player for p in match.participants.order_by("pk") if p.team == team]
        for team in (Team.A, Team.B)
    }
    assert teams == {Team.A: players[:2], Team.B: players[2:]}


def test_left_out_settings_get_the_defaults(
    event: Event, application: PartnerApplication
) -> None:
    submission, resolved = _resolved_payload(event, _players(2))

    match = record_submission(
        submission, resolved, submitted_by_application=application
    ).match

    assert match.scoring_type == ScoringType.SIDE_OUT
    assert match.game_target == GameTarget.ELEVEN
    assert match.best_of == BestOf.ONE


def test_six_games_are_refused_by_validate_match(
    event: Event, application: PartnerApplication
) -> None:
    submission, resolved = _resolved_payload(
        event, _players(2), games=[{"team_a": 11, "team_b": 5}] * 6
    )

    with pytest.raises(MatchValidationError) as caught:
        record_submission(submission, resolved, submitted_by_application=application)

    assert "too_many_games" in {issue.code for issue in caught.value.issues}
    assert not Match.objects.exists()


def test_a_refused_application_gets_permission_denied_before_validation(
    event: Event,
) -> None:
    unapproved: PartnerApplication = PartnerApplicationFactory.create(
        organizer=event.organizer
    )
    submission, resolved = _resolved_payload(
        event, _players(2), games=[{"team_a": 3, "team_b": 2}]
    )

    with pytest.raises(MatchPermissionDenied):
        record_submission(submission, resolved, submitted_by_application=unapproved)


# Output


def test_submitted_match_out_shows_the_recorded_match(
    event: Event, application: PartnerApplication
) -> None:
    players = _players(2)
    submission, resolved = _resolved_payload(event, players)
    match = record_submission(
        submission, resolved, submitted_by_application=application
    ).match
    loaded = (
        Match.objects.select_related("event", "club")
        .prefetch_related("participants__player", "games")
        .get(pk=match.pk)
    )

    out = submitted_match_out(
        loaded,
        held=False,
        player_ref=lambda p: PlayerRefOut(
            code=p.player.public_code, platform_player_id=None
        ),
    )

    assert isinstance(out, SubmittedMatchOut)
    data = out.model_dump(mode="json")
    assert set(data) == {
        "code",
        "external_id",
        "status",
        "held",
        "event",
        "club",
        "played_on",
        "location",
        "format",
        "scoring_type",
        "win_by",
        "score_cap",
        "best_of",
        "game_target",
        "team_a",
        "team_b",
        "games",
        "event_label",
        "bracket_label",
        "match_type",
        "created_at",
        "correction",
    }
    assert data["match_type"] == event.kind
    assert data["correction"] is None
    assert data["code"] == match.public_code
    assert data["external_id"] == submission.external_id
    assert data["status"] == "confirmed"
    assert data["event"] == event.public_code
    assert data["club"] is None
    assert data["team_a"] == [
        {"code": players[0].public_code, "platform_player_id": None}
    ]
    assert data["team_b"] == [
        {"code": players[1].public_code, "platform_player_id": None}
    ]
    assert data["games"] == [{"number": 1, "team_a": 11, "team_b": 7}]


def test_a_failure_item_carries_the_error_body() -> None:
    item = SubmissionFailureOut.model_validate(
        {
            "external_id": None,
            "code": "validation_error",
            "message": "The request is not valid.",
            "errors": [{"field": "games", "code": "no_games", "message": "x"}],
        }
    )

    assert item.errors[0].field == "games"


# OpenAPI


def test_the_document_publishes_the_submission_schemas() -> None:
    schemas = api.get_openapi_schema(path_prefix="")["components"]["schemas"]

    for name in (
        "MatchSubmissionIn",
        "SubmittedMatchOut",
        "SubmissionFailureOut",
        "PlayerRefIn",
        "PlayerRefOut",
        "ErrorResponse",
    ):
        assert name in schemas
    # ``event`` may be left out for a match with no Event (#555).
    assert set(schemas["MatchSubmissionIn"]["required"]) == {
        "external_id",
        "played_on",
        "format",
        "team_a",
        "team_b",
        "games",
    }
    assert set(schemas["MatchSubmissionIn"]["properties"]) == set(
        MatchSubmissionIn.model_fields
    )
    assert schemas["MatchSubmissionIn"]["properties"]["external_id"]["maxLength"] == 128


def test_a_self_report_confirmed_before_is_returned_as_stored(
    event: Event, application: PartnerApplication
) -> None:
    players = _players(2)
    pending = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:],
        games=[(11, 7)],
        played_on=PLAYED_ON,
        submitted_by_user=players[0].account,
    ).match
    confirmed_by_duplicate(pending, application)
    submission, resolved = _resolved_payload(event, players)

    recorded = record_submission(
        submission, resolved, submitted_by_application=application
    )
    loaded = (
        Match.objects.select_related("event", "club")
        .prefetch_related("participants__player", "games")
        .get(pk=recorded.match.pk)
    )
    out = submitted_match_out(
        loaded,
        held=False,
        player_ref=lambda p: PlayerRefOut(
            code=p.player.public_code, platform_player_id=None
        ),
    )

    assert recorded.created is False
    assert recorded.match.pk == pending.pk
    assert out.event is None
    assert out.external_id == ""
    assert out.status == MatchStatus.CONFIRMED
    # As stored: the players' own report keeps its type.
    assert out.match_type == MatchType.SELF_REPORTED


def test_length_messages_use_the_right_article() -> None:
    with pytest.raises(ValidationError) as external:
        MatchSubmissionIn.model_validate(_payload(external_id="s" * 129))
    with pytest.raises(ValidationError) as label:
        MatchSubmissionIn.model_validate(_payload(event_label="s" * 201))

    assert _messages(external.value) == [
        "Enter an external ID of at most 128 characters."
    ]
    assert _messages(label.value) == ["Enter an event label of at most 200 characters."]


def test_a_retry_after_confirming_a_self_report(
    event: Event, application: PartnerApplication
) -> None:
    players = _players(2)
    pending = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:],
        games=[(11, 7)],
        played_on=PLAYED_ON,
        submitted_by_user=players[0].account,
    ).match
    submission, resolved = _resolved_payload(event, players)
    confirmed_by_duplicate(pending, application)

    single = record_submission(
        submission, resolved, submitted_by_application=application
    )
    batch = SubmissionBatch.objects.create(
        submitted_by_application=application, event=event
    )
    with pytest.raises(DuplicateMatchError) as caught:
        record_submission(
            submission,
            resolved,
            submitted_by_application=application,
            submission_batch=batch,
        )

    assert (single.match.pk, single.created) == (pending.pk, False)
    assert caught.value.kind == DuplicateKind.DUPLICATE_MATCH
    assert caught.value.existing_code is None
