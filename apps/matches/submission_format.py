"""The open submission format, version 1 (#80).

This is the one documented schema every partner integration uses to send
a match: the single submission endpoint (#32), the bulk endpoint (#72),
and, through its own column map, the CSV upload (#71). The partner doc is
``docs/partners/match-payload.md``; change it in the same change as any
field here.

The API path version (``/api/v1/``) carries the format version. A
breaking change is a new format version in a new module, never a change
to the meaning of a field here. Adding an optional field is not breaking.

Every path records through ``record_match()``, so through
``validate_match()``: this module only parses the payload, resolves its
references (``resolve_submission``), and passes its fields on
(``record_submission``). It holds no score rule of its own.

The partner endpoints check and record each match through
``apps.matches.partner_submissions`` (ADR 0085's order): the Event by
code, the application's authority for it
(``permissions.can_submit_for_event``), or with no Event its direct
authority and the grant of a Club it names
(``permissions.can_submit_direct``, ADR 0128, #555, #556), before
``resolve_submission`` (with
``apps.platform_links.services.platform_player_resolver(application)``,
#82, ADR 0083), then ``record_submission`` in its own transaction, with
issues located by ``located()``. Resolution runs before
``record_match()``'s permission check, so on its own it would tell any
caller whether a Player, Event, or Club code exists and whether a
Player's Account is active, players aged 13 to 17 included.

The single endpoint (#32) is ``submit_partner_match`` in
``apps/matches/api.py``: it locates issues under ``body`` and answers
with ``submitted_match_out()`` through ``apps.matches.partner_reads``. A
``RecordedMatch`` with ``created=False`` (the application confirmed the
players' own report before #712 and sends the match again: that match, as
stored: its own ``external_id``, possibly
empty, its own Event, possibly none, and its own team order) answers 200
instead of 201.

The bulk endpoint (#72, ADR 0091) is ``submit_partner_matches_bulk``: it
takes ``PartnerBulkSubmissionIn`` (1 to ``PARTNER_BULK_MAX`` items, each
parsed on its own as ``MatchSubmissionIn``), records each match in its
own transaction with one ``SubmissionBatch`` for the request, and
answers ``PartnerBulkSubmissionOut``: ``BulkSucceededOut`` for each match
recorded, and ``SubmissionFailureOut`` for each that was not, with issues
under ``body.matches.<index>``.

The bulk check (#296, ADR 0092) is ``check_partner_matches_bulk``: the
same body, each item run through ``check_submission`` (the arguments
``record_submission`` passes, built by one function, ``_match_kwargs``)
and the duplicate lookups, writing nothing. It answers
``PartnerBulkCheckOut``: ``BulkCheckPassedOut`` for each match that
would be recorded now, and ``SubmissionFailureOut`` for each that would
not.

A partner corrects a match it submitted with ``PartnerMatchCorrectionIn``
(``update_partner_match``, #33): the same match fields without
``external_id``, ``event``, and ``club``, which the Correction keeps, and
``resolve_correction`` finds its players by the same rules for the stored
match's Event, or with no Event (the application's own direct match)
through the player's own links only; a team left out keeps the stored
match's team.
``PartnerMatchVoidIn`` is the optional body of its void
(``void_partner_match``). Both take a ``reason`` only for a disputed
match, with or without an Event (#558).

``player_ref`` shows each player's ``platform_player_id`` only through
``shared_platform_player_ids``, which leaves out players whose birth
year and month were removed or whose Account is inactive. A player aged
13 to 17 is shown like an adult (ADR 0123).

``played_at`` is the optional start time (#941, ADR 0179), read by
``apps.matches.start_time``. No partner response shows it:
``SubmittedMatchOut`` does not have it. Each player of the match finds it in
their own data export.

No field carries a row id, a player's name, a birthdate, payment status,
or an entitlement. Unknown keys are ignored, so a platform can send the
extra keys of its existing payload.
"""

import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Annotated, Any, Self

from django.core.exceptions import ImproperlyConfigured
from django.db import models
from ninja import Schema
from pydantic import (
    AfterValidator,
    BeforeValidator,
    Field,
    GetJsonSchemaHandler,
    PlainValidator,
    TypeAdapter,
    ValidationInfo,
    WithJsonSchema,
    field_validator,
    model_validator,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, PydanticCustomError

from apps.clubs.models import Club
from apps.clubs.visibility import shown_clubs
from apps.events.models import Event
from apps.matches.models import (
    BestOf,
    DirectMatchType,
    GameTarget,
    Match,
    MatchFormat,
    MatchParticipant,
    MatchStatus,
    MatchType,
    ScoringType,
    SubmissionBatch,
    Team,
    WinBy,
)
from apps.matches.schemas import (
    CORRECTED_PLAYED_ON_DESCRIPTION,
    MAX_TEAM_ENTRIES,
    PLAYED_ON_DESCRIPTION,
    GameOut,
    GameScores,
    ReasonText,
    _at_most,
)
from apps.matches.services import (
    MatchDraft,
    MatchIssue,
    MatchValidationError,
    RecordedMatch,
    check_match_submission,
    record_match,
)
from apps.matches.start_time import (
    StartTimeError,
    check_start_date,
    offset_minutes,
    parse_start_time,
)
from apps.players.models import Player
from apps.public_ids.codes import CodeType, normalize
from config.api_errors import FieldError

if TYPE_CHECKING:
    from apps.partners.models import PartnerApplication

SUBMISSION_FORMAT_VERSION = 1


def _max_length(name: str) -> int:
    """The ``Match`` field's own length limit, so it is never retyped."""
    field = Match._meta.get_field(name)
    if not isinstance(field, models.CharField) or field.max_length is None:
        raise ImproperlyConfigured(f"Match.{name} is not a limited text field.")
    return field.max_length


EXTERNAL_ID_MAX = _max_length("external_id")
LOCATION_MAX = _max_length("location")
EVENT_LABEL_MAX = _max_length("event_label")
BRACKET_LABEL_MAX = _max_length("bracket_label")
PLATFORM_PLAYER_ID_MAX = 128

UNKNOWN_PLAYER_MESSAGE = "No player has this OPEN Code."
UNMAPPED_PLAYER_MESSAGE = (
    "No confirmed mapping links this platform player ID to an OPEN player."
)
UNKNOWN_EVENT_MESSAGE = "No event has this OPEN Code."
UNKNOWN_CLUB_MESSAGE = "No club has this OPEN Code."
PLAYER_REFERENCE_MESSAGE = (
    "Give exactly one of an OPEN player code or a platform player ID."
)

# Control characters and lone surrogates. Postgres refuses a NUL in text,
# which would be a 500.
_REFUSED_CATEGORIES = frozenset({"Cc", "Cs"})


def _has_control(value: str) -> bool:
    return any(unicodedata.category(char) in _REFUSED_CATEGORIES for char in value)


def _with_article(label: str) -> str:
    """``label`` after "a" or "an". Every label here is a fixed name whose
    first letter decides it (an external ID, a location)."""
    return f"an {label}" if label[0] in "aeiou" else f"a {label}"


def _identifier(label: str, limit: int) -> Callable[[str], str]:
    """A check for a partner's identifier, with fixed text.

    It refuses a control character, a blank value, leading or trailing
    whitespace (the ``external_id`` check constraint refuses it too), and a
    value over ``limit`` characters. No message repeats the value.
    """

    def check(value: str) -> str:
        if _has_control(value):
            raise PydanticCustomError(
                "invalid", f"The {label} has a character not allowed."
            )
        if not value.strip():
            raise PydanticCustomError("blank", f"Enter the {label}.")
        if value != value.strip():
            raise PydanticCustomError(
                "whitespace", f"The {label} may not start or end with a space."
            )
        if len(value) > limit:
            raise PydanticCustomError(
                "too_long",
                f"Enter {_with_article(label)} of at most {limit} characters.",
            )
        return value

    return check


def _optional_text(label: str, limit: int) -> Callable[[str], str]:
    """A check for optional free text: no control character, at most
    ``limit`` characters. No message repeats the value."""

    def check(value: str) -> str:
        if _has_control(value):
            raise PydanticCustomError(
                "invalid", f"The {label} has a character not allowed."
            )
        if len(value) > limit:
            raise PydanticCustomError(
                "too_long",
                f"Enter {_with_article(label)} of at most {limit} characters.",
            )
        return value

    return check


ExternalId = Annotated[
    str,
    AfterValidator(_identifier("external ID", EXTERNAL_ID_MAX)),
    Field(json_schema_extra={"minLength": 1, "maxLength": EXTERNAL_ID_MAX}),
]
PlatformPlayerId = Annotated[
    str,
    AfterValidator(_identifier("platform player ID", PLATFORM_PLAYER_ID_MAX)),
    Field(json_schema_extra={"minLength": 1, "maxLength": PLATFORM_PLAYER_ID_MAX}),
]
LocationText = Annotated[
    str,
    AfterValidator(_optional_text("location", LOCATION_MAX)),
    Field(json_schema_extra={"maxLength": LOCATION_MAX}),
]
EventLabelText = Annotated[
    str,
    AfterValidator(_optional_text("event label", EVENT_LABEL_MAX)),
    Field(json_schema_extra={"maxLength": EVENT_LABEL_MAX}),
]
BracketLabelText = Annotated[
    str,
    AfterValidator(_optional_text("bracket label", BRACKET_LABEL_MAX)),
    Field(json_schema_extra={"maxLength": BRACKET_LABEL_MAX}),
]


class PlayerRefIn(Schema):
    """One player: exactly one of an OPEN player code (``code``) or the
    platform's own player ID (``platform_player_id``). A platform ID finds
    a player only through the player's own Log in with OPEN link (#75) or
    an Organizer's confirmed link that it has not superseded (#82); on a
    match with no Event, only through the player's own link (#555). A name
    never finds or creates a player (decision F5)."""

    code: str | None = None
    platform_player_id: PlatformPlayerId | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.code is None) == (self.platform_player_id is None):
            raise PydanticCustomError("player_reference", PLAYER_REFERENCE_MESSAGE)
        return self


PlayerRefs = Annotated[
    list[PlayerRefIn],
    BeforeValidator(
        _at_most(
            MAX_TEAM_ENTRIES, f"Enter at most {MAX_TEAM_ENTRIES} players for a team."
        )
    ),
    Field(json_schema_extra={"maxItems": MAX_TEAM_ENTRIES}),
]


# The labels an app with direct authority gives a match with no Event
# (#555, ADR 0128). The values only, so the document shows no internal
# description of ``DirectMatchType``.
PartnerMatchType = Annotated[
    DirectMatchType,
    WithJsonSchema({"type": "string", "enum": [str(v) for v in DirectMatchType]}),
]
MATCH_TYPE_DESCRIPTION = (
    "Only for a match with no `event`, from an application approved to "
    "submit matches directly: `tournament`, `league`, or `rec_verified`. "
    "Required then, and refused with an `event`, whose kind sets the type."
)
EVENT_DESCRIPTION = (
    "The Event's OPEN Code. Leave it out (or null) only for a match with "
    "no Event, from an application approved to submit matches directly."
)


def _start_time(value: object) -> datetime:
    try:
        return parse_start_time(value)
    except StartTimeError as error:
        raise PydanticCustomError(error.code, error.message) from None


# The document shows plain text, not ``format: date-time``: a client made
# from that format would write its own date object, often with a Z, and lose
# the offset of the place. A plain validator, so pydantic never reads a
# number as a Unix time.
StartTime = Annotated[
    datetime, PlainValidator(_start_time), WithJsonSchema({"type": "string"})
]
_START_TIME_FORM = (
    "The time the match started, in local time, with the UTC offset of the "
    "place, such as `2026-06-01T18:30-05:00`. Its date must be `played_on`. "
    "Seconds are optional. A time with no offset, or with `Z`, is refused. "
    "No partner response shows it. Each player of the match finds it in their "
    "own data export."
)
START_TIME_DESCRIPTION = f"{_START_TIME_FORM} Left out or null, no start time."
CORRECTED_START_TIME_DESCRIPTION = (
    f"{_START_TIME_FORM} Left out or null, the stored one is kept while "
    "`played_on` stays the same, and cleared when it changes."
)


def _on_date_played(
    played_at: datetime | None, info: ValidationInfo
) -> datetime | None:
    """Refuse a start time on another date than ``played_on``, which is
    read first. When ``played_on`` itself failed, only its error shows."""
    played_on = info.data.get("played_on")
    if played_at is not None and played_on is not None:
        try:
            check_start_date(played_at, played_on)
        except StartTimeError as error:
            raise PydanticCustomError(error.code, error.message) from None
    return played_at


class MatchSubmissionIn(Schema):
    """A partner's match, in the open submission format, version 1.

    ``external_id`` is the partner's own identifier for the match, unique
    per application. ``event`` is the Event's OPEN Code. An application
    approved to submit matches directly may leave it out for a match with
    no Event, and then labels the match with ``match_type``:
    ``tournament``, ``league``, or ``rec_verified``. With an Event,
    ``match_type`` is refused and the Event's kind sets it. ``club`` is a
    Club's OPEN Code; with no Event, the Club must grant the application
    (#556). A Club that is not available now, because an OPEN moderator took
    its page down, is refused: with an Event as unknown (422
    ``unknown_club``), with no Event with 403 ``forbidden`` (#888).
    ``played_at`` is the optional start time, with the UTC offset of the
    place, on ``played_on``. A missing one means no start time.
    A missing scoring type means side-out, a missing game target 11, a
    missing win-by 2, a missing score cap none (#564), and a missing
    best-of is inferred from the games. Each team is a list of
    player references; each game the points each team won. The field
    names are ``record_match()``'s argument names, so its issues name the
    payload fields.
    """

    external_id: ExternalId
    event: str | None = Field(default=None, description=EVENT_DESCRIPTION)
    club: str | None = None
    played_on: date = Field(description=PLAYED_ON_DESCRIPTION)
    played_at: StartTime | None = Field(
        default=None, description=START_TIME_DESCRIPTION
    )
    location: LocationText = ""
    format: MatchFormat
    scoring_type: ScoringType | None = None
    best_of: BestOf | None = None
    game_target: GameTarget | None = None
    win_by: WinBy | None = Field(
        default=None,
        description="The margin a game is won by, 1 or 2. Left out, 2.",
    )
    score_cap: int | None = Field(
        default=None,
        description=(
            "The score a game ends at whatever the margin, above the game "
            "target. Left out or null, no cap."
        ),
    )
    team_a: PlayerRefs
    team_b: PlayerRefs
    games: GameScores
    event_label: EventLabelText = ""
    bracket_label: BracketLabelText = ""
    match_type: PartnerMatchType | None = Field(
        default=None, description=MATCH_TYPE_DESCRIPTION
    )

    _played_at_on_played_on = field_validator("played_at")(_on_date_played)


class PartnerMatchCorrectionIn(Schema):
    """A partner's correction of a match it submitted.

    The submission format's match fields without ``external_id``,
    ``event``, ``club``, and ``match_type``: a Correction keeps the
    corrected match's (ADR 0013, ADR 0035). ``played_on``, ``format``,
    and the games are given whole, as in a submission. A team left out (or null) keeps the stored match's
    players on that team, even one whose Account was deleted, whom the
    partner cannot name (ADR 0048). A ``location``,
    ``scoring_type``, ``game_target``, ``win_by``, ``event_label``, or
    ``bracket_label`` left out (or null) keeps the stored match's value. A
    ``score_cap`` left out keeps the stored match's cap (which must still
    be above the game target), and a null one removes it, unlike the
    other settings, where null keeps the stored value. A ``played_at`` left
    out (or null) keeps the stored start time while ``played_on`` stays the
    same, and clears it when ``played_on`` changes. A missing ``best_of`` is inferred from the games. ``reason`` is only for
    a disputed match, where it is required. It is kept in the match's
    audit log, which cannot be erased, so it should not name a player.
    """

    played_on: date = Field(description=CORRECTED_PLAYED_ON_DESCRIPTION)
    played_at: StartTime | None = Field(
        default=None, description=CORRECTED_START_TIME_DESCRIPTION
    )
    location: LocationText | None = None
    format: MatchFormat
    scoring_type: ScoringType | None = None
    best_of: BestOf | None = None
    game_target: GameTarget | None = None
    win_by: WinBy | None = Field(
        default=None,
        description="The margin a game is won by, 1 or 2. Left out, the stored one.",
    )
    score_cap: int | None = Field(
        default=None,
        description=(
            "The score a game ends at whatever the margin, above the game "
            "target. Left out, the stored one; null, no cap (unlike the "
            "other fields, where null keeps the stored value)."
        ),
    )
    team_a: PlayerRefs | None = None
    team_b: PlayerRefs | None = None
    games: GameScores
    event_label: EventLabelText | None = None
    bracket_label: BracketLabelText | None = None
    reason: ReasonText | None = None

    _played_at_on_played_on = field_validator("played_at")(_on_date_played)


class PartnerMatchVoidIn(Schema):
    """The optional body of a partner's void.

    ``reason`` is only for a disputed match, where it is required. It is
    kept in the match's audit log, which cannot be erased, so it should
    not name a player.
    """

    reason: ReasonText | None = None


# Called with the row id of the submission's Event's Organizer, and the
# platform player ID. ``resolve_submission`` takes the Organizer from the
# Event it found, never from the caller, so an Organizer's link only ever
# resolves for the Events of the Organizer that made it (ADR 0083); the
# player's own Log in with OPEN link (#75) resolves for every Organizer.
# ``None`` is no Organizer: a match with no Event (#555, ADR 0128), for
# which only the player's own link resolves.
PlatformPlayerResolver = Callable[[int | None, str], Player | None]


def no_platform_mapping(
    organizer_id: int | None, platform_player_id: str
) -> Player | None:
    """The default: no platform ID resolves, so each fails its match with
    ``unmapped_player``. The partner endpoints (#32, #72) pass
    ``apps.platform_links.services.platform_player_resolver`` instead."""
    return None


@dataclass(frozen=True)
class ResolvedSubmission:
    """A submission's records: its Event (None for a match with no Event,
    #555), Club, and each team's Players."""

    event: Event | None
    club: Club | None
    team_a: tuple[Player, ...]
    team_b: tuple[Player, ...]


_TEAMS = ("team_a", "team_b")


def resolve_submission(
    submission: MatchSubmissionIn,
    *,
    resolve_platform_player: PlatformPlayerResolver = no_platform_mapping,
) -> ResolvedSubmission:
    """Find the Event, Club, and Players a submission names.

    Raises one ``MatchValidationError`` with every issue, each with fixed
    text that never repeats a submitted value. Field paths are relative to
    the submission (``event``, ``club``, ``team_a.0``); the caller puts
    them under its own prefix with ``located()`` (``body`` for the single
    endpoint, the item's place for bulk).

    An OPEN code no active Account's Player has is ``unknown_player``
    (ADR 0048); a platform ID with neither the player's own link (#75)
    nor a confirmed, unsuperseded link of the Event's Organizer, or one
    linked to a Player whose Account is inactive, is
    ``unmapped_player``. With an unknown Event, platform IDs are not
    looked up and get no issue: ``unknown_event`` fails the match.

    A submission with no ``event`` is a match with no Event (#555, ADR
    0128): no Event is looked up, and a platform ID resolves through the
    resolver with no Organizer (``None``), so only the player's own link
    of the application counts.

    This runs before ``record_match()``'s permission check, so it reveals
    whether a Player, Event, or Club code exists, and whether a Player's
    Account is active, to any caller, players aged 13 to 17 included.
    Callers (#32, #72) check the application's authority for the Event,
    or its direct authority (and the Club's grant) for a match with no
    Event, first, and decide whether to answer an unknown Event with 403.
    """
    issues: list[MatchIssue] = []

    direct = submission.event is None
    event: Event | None = None
    if submission.event is not None:
        event_code = normalize(submission.event, CodeType.EVENT)
        event = (
            Event.objects.filter(public_code=event_code).first()
            if event_code is not None
            else None
        )
        if event is None:
            issues.append(MatchIssue("event", "unknown_event", UNKNOWN_EVENT_MESSAGE))

    club: Club | None = None
    if submission.club is not None:
        club_code = normalize(submission.club, CodeType.CLUB)
        club = (
            shown_clubs().filter(public_code=club_code).first()
            if club_code is not None
            else None
        )
        if club is None:
            issues.append(MatchIssue("club", "unknown_club", UNKNOWN_CLUB_MESSAGE))

    # With an unknown Event, no platform ID is looked up, and a platform
    # reference gets no issue of its own: ``unknown_event`` already fails
    # the match, and ``unmapped_player`` would wrongly say a link is
    # missing.
    teams = _resolve_players(
        submission.team_a,
        submission.team_b,
        organizer_id=event.organizer_id if event is not None else None,
        platform_ids=direct or event is not None,
        resolve_platform_player=resolve_platform_player,
        issues=issues,
    )

    if issues or (event is None and not direct):
        raise MatchValidationError(issues)
    return ResolvedSubmission(
        event=event,
        club=club,
        team_a=tuple(teams["team_a"]),
        team_b=tuple(teams["team_b"]),
    )


def _resolve_players(
    team_a: list[PlayerRefIn],
    team_b: list[PlayerRefIn],
    *,
    organizer_id: int | None,
    platform_ids: bool,
    resolve_platform_player: PlatformPlayerResolver,
    issues: list[MatchIssue],
) -> dict[str, list[Player]]:
    """Each team's Players. Adds an issue to ``issues`` for each reference
    that finds none (``resolve_submission``'s rules).

    Platform IDs resolve for ``organizer_id`` (None for a match with no
    Event, #555), and only when ``platform_ids``: otherwise a platform
    reference is neither looked up nor given an issue.
    """
    refs: dict[str, list[PlayerRefIn]] = {
        "team_a": team_a,
        "team_b": team_b,
    }
    codes = {
        (team, index): normalize(ref.code, CodeType.PLAYER)
        for team in _TEAMS
        for index, ref in enumerate(refs[team])
        if ref.code is not None
    }
    wanted = {code for code in codes.values() if code is not None}
    by_code = {
        player.public_code: player
        for player in Player.objects.filter(
            public_code__in=wanted, account__is_active=True
        )
    }
    mapped: dict[tuple[str, int], Player | None] = {}
    if platform_ids:
        mapped = {
            (team, index): resolve_platform_player(organizer_id, ref.platform_player_id)
            for team in _TEAMS
            for index, ref in enumerate(refs[team])
            if ref.platform_player_id is not None
        }
    active = set(
        Player.objects.filter(
            pk__in=[player.pk for player in mapped.values() if player is not None],
            account__is_active=True,
        ).values_list("pk", flat=True)
    )

    teams: dict[str, list[Player]] = {team: [] for team in _TEAMS}
    for team in _TEAMS:
        for index in range(len(refs[team])):
            key = (team, index)
            if key in codes:
                code = codes[key]
                found = by_code.get(code) if code is not None else None
                if found is None:
                    issues.append(
                        MatchIssue(
                            f"{team}.{index}", "unknown_player", UNKNOWN_PLAYER_MESSAGE
                        )
                    )
                else:
                    teams[team].append(found)
            elif platform_ids:
                player = mapped[key]
                if player is None or player.pk not in active:
                    issues.append(
                        MatchIssue(
                            f"{team}.{index}",
                            "unmapped_player",
                            UNMAPPED_PLAYER_MESSAGE,
                        )
                    )
                else:
                    teams[team].append(player)

    return teams


def resolve_correction(
    correction: PartnerMatchCorrectionIn,
    match: Match,
    *,
    resolve_platform_player: PlatformPlayerResolver = no_platform_mapping,
) -> ResolvedSubmission:
    """Find the Players a partner's correction of ``match`` names (#33).

    By ``resolve_submission``'s rules and with its fixed-text issues
    (``unknown_player``, ``unmapped_player``), with paths relative to the
    correction (``team_a.0``), for the stored match's Event: a platform
    ID resolves through that Event's Organizer. A stored match with no
    Event that an application submitted (a direct match, #555, ADR 0128)
    resolves with no Organizer, so only the player's own link counts. A
    team left out is the
    stored match's team, its Players in stored order, read by id, so a
    Player whose Account is inactive stays (``edit_match`` allows the
    corrected match's own players). The Event and Club are the stored
    match's, which a correction keeps, so no issue names them. Call it
    only after the caller's authority check for the match.
    """
    stored = Match.objects.select_related("event", "club").get(pk=match.pk)
    if stored.event is None and stored.submitted_by_application_id is None:
        raise ValueError(
            "A partner corrects only a match with an Event or its own direct match."
        )
    issues: list[MatchIssue] = []
    teams = _resolve_players(
        correction.team_a or [],
        correction.team_b or [],
        organizer_id=stored.event.organizer_id if stored.event is not None else None,
        platform_ids=True,
        resolve_platform_player=resolve_platform_player,
        issues=issues,
    )
    if issues:
        raise MatchValidationError(issues)
    for name, given, side in (
        ("team_a", correction.team_a, Team.A),
        ("team_b", correction.team_b, Team.B),
    ):
        if given is None:
            teams[name] = [
                participant.player
                for participant in MatchParticipant.objects.filter(
                    match_id=stored.pk, team=side
                )
                .select_related("player")
                .order_by("pk")
            ]
    return ResolvedSubmission(
        event=stored.event,
        club=stored.club,
        team_a=tuple(teams["team_a"]),
        team_b=tuple(teams["team_b"]),
    )


def located(error: MatchValidationError, prefix: str) -> MatchValidationError:
    """The same issues with each field path under ``prefix`` (such as
    ``body``)."""
    return MatchValidationError(
        [
            MatchIssue(f"{prefix}.{issue.field}", issue.code, issue.message)
            for issue in error.issues
        ]
    )


def _match_kwargs(
    submission: MatchSubmissionIn, resolved: ResolvedSubmission
) -> dict[str, Any]:
    """Every payload field as ``record_match()``'s keyword arguments, but
    the submitter and the batch. ``record_submission`` and
    ``check_submission`` both build them here, so the dry run (#296) and
    a real submission cannot pass different values."""
    played_at = submission.played_at
    return {
        "format": submission.format,
        "team_a": resolved.team_a,
        "team_b": resolved.team_b,
        "games": [(game.team_a, game.team_b) for game in submission.games],
        "played_on": submission.played_on,
        "played_at": played_at,
        "played_at_utc_offset": (
            offset_minutes(played_at) if played_at is not None else None
        ),
        "best_of": submission.best_of,
        "game_target": submission.game_target,
        "scoring_type": submission.scoring_type,
        "win_by": submission.win_by,
        "score_cap": submission.score_cap,
        "external_id": submission.external_id,
        "event": resolved.event,
        "club": resolved.club,
        "location": submission.location,
        "event_label": submission.event_label,
        "bracket_label": submission.bracket_label,
        "match_type": submission.match_type,
    }


def record_submission(
    submission: MatchSubmissionIn,
    resolved: ResolvedSubmission,
    *,
    submitted_by_application: "PartnerApplication",
    submission_batch: SubmissionBatch | None = None,
) -> RecordedMatch:
    """Record ``submission`` through ``record_match()`` (so
    ``validate_match()``) with every payload field.

    Raises what ``record_match()`` raises: ``MatchPermissionDenied`` first,
    then ``MatchValidationError`` or ``DuplicateMatchError``.

    ``created`` is False only when this application confirmed the players'
    own report of the match before #712: a submission with an
    ``external_id`` confirms no report any more (ADR 0148). That match is
    returned as stored, with an empty ``external_id``, no Event, and its
    own team order; nothing from the submission is stored. The caller
    must tell the partner: the single endpoint answers 200 (#32). The bulk
    endpoint (#72) passes a batch, so it never sees this. Call it in its
    own transaction, never several times inside one outer
    ``transaction.atomic()`` (CLAUDE.md, Matches).
    """
    return record_match(
        **_match_kwargs(submission, resolved),
        submitted_by_application=submitted_by_application,
        submission_batch=submission_batch,
    )


def check_submission(
    submission: MatchSubmissionIn,
    resolved: ResolvedSubmission,
    *,
    submitted_by_application: "PartnerApplication",
) -> MatchDraft:
    """``record_match()``'s pre-write checks for ``submission``
    (``check_match_submission``), with the arguments ``record_submission``
    passes, and no batch.

    Raises ``MatchPermissionDenied`` first, then ``MatchValidationError``.
    Returns the validated, unsaved draft, whose ``external_id`` and
    ``fingerprint`` are in their stored form. It writes nothing and takes
    no lock, so it does not look for duplicates: the bulk check (#296,
    ADR 0092) does that after it.
    """
    return check_match_submission(
        **_match_kwargs(submission, resolved),
        submitted_by_application=submitted_by_application,
    )


class PlayerRefOut(Schema):
    """A player in a submitted match.

    ``code`` is the player's OPEN Code, null when the player is hidden:
    with birth year and month removed, or with an inactive Account
    (``apps.players.sharing.shared_with_partners``, #32). A player aged
    13 to 17 is shown like an adult (ADR 0123).
    ``platform_player_id`` is the application's own ID for the player when
    it has the player's own link (#75) or a confirmed, unsuperseded link
    of the Event's Organizer (#82), and may be shared
    (``shared_platform_player_ids``), else null. A match with no Event
    shows only the player's own link (#555).
    """

    code: str | None
    platform_player_id: str | None


class SubmittedMatchOut(Schema):
    """A match a partner submitted, as OPEN recorded it.

    ``code`` is the match's OPEN Code. ``held`` is true while an open
    possible duplicate flag holds it from counting. ``event`` is the
    Event's OPEN Code, null when the stored match has none. ``scoring_type``,
    ``best_of``, ``game_target``, ``win_by``, and ``score_cap`` (null for
    no cap) are the values OPEN stored, with the
    defaults and inference applied. ``match_type`` is the stored kind of
    play: your own label for a match with no Event, the Event's kind when
    the match was recorded for a match with one, and ``self_reported``
    only for a match the players reported themselves that an earlier
    submission of yours confirmed. ``correction`` is the OPEN Code of the match that
    corrected this one (#32), only when the same application submitted
    that correction, else null. It is always null in the submission
    response.
    """

    code: str
    external_id: str
    status: MatchStatus
    held: bool
    event: str | None
    club: str | None
    played_on: date
    location: str
    format: MatchFormat
    scoring_type: ScoringType
    best_of: BestOf
    game_target: GameTarget
    win_by: WinBy
    score_cap: int | None
    team_a: list[PlayerRefOut]
    team_b: list[PlayerRefOut]
    games: list[GameOut]
    event_label: str
    bracket_label: str
    match_type: MatchType
    created_at: datetime
    correction: str | None = None


def submitted_match_out(
    match: Match,
    *,
    held: bool,
    player_ref: Callable[[MatchParticipant], PlayerRefOut],
    correction: str | None = None,
) -> SubmittedMatchOut:
    """The response for a submitted ``match``.

    Reads ``match.participants`` (in row order) and ``match.games`` (in
    game order), and the Event and Club, so load the match with them
    (``select_related("event", "club")`` and the participants' players
    prefetched) to keep the query count fixed. ``player_ref`` shows each
    participant. ``correction`` is the correcting match's OPEN Code, when
    the caller may name it.
    """
    participants = sorted(match.participants.all(), key=lambda p: p.pk)
    games = sorted(match.games.all(), key=lambda g: g.game_number)
    event = match.event
    return SubmittedMatchOut(
        code=match.public_code,
        external_id=match.external_id,
        status=MatchStatus(match.status),
        held=held,
        event=event.public_code if event is not None else None,
        club=match.club.public_code if match.club is not None else None,
        played_on=match.played_on,
        location=match.location,
        format=MatchFormat(match.format),
        scoring_type=ScoringType(match.scoring_type),
        best_of=BestOf(match.best_of),
        game_target=GameTarget(match.game_target),
        win_by=WinBy(match.win_by),
        score_cap=match.score_cap,
        team_a=[player_ref(p) for p in participants if p.team == Team.A],
        team_b=[player_ref(p) for p in participants if p.team == Team.B],
        games=[
            GameOut(number=g.game_number, team_a=g.team_a_score, team_b=g.team_b_score)
            for g in games
        ],
        event_label=match.event_label,
        bracket_label=match.bracket_label,
        match_type=MatchType(match.match_type),
        created_at=match.created_at,
        correction=correction,
    )


class SubmissionFailureOut(Schema):
    """One match a bulk request could not record: the partner's
    identifier (null when the item had none that passes the
    ``external_id`` rules) and the same error body the single endpoint
    returns for that match, its field paths under
    ``body.matches.<index>``."""

    external_id: str | None
    code: str
    message: str
    errors: list[FieldError]


# A bulk request (#72) takes at most this many matches. It keeps the
# largest valid request under the 2.5 MiB body limit (ADR 0040, ADR 0091)
# and a full request's re-check within one read of the match list.
PARTNER_BULK_MAX = 100
BULK_COUNT_MESSAGE = f"Enter from 1 to {PARTNER_BULK_MAX} matches."


def _bulk_count(value: object) -> object:
    """Refuse a list of no matches or more than ``PARTNER_BULK_MAX``, with
    fixed text, before any item is read."""
    if isinstance(value, list) and not 1 <= len(value) <= PARTNER_BULK_MAX:
        raise PydanticCustomError("match_count", BULK_COUNT_MESSAGE)
    return value


class _ShownAsSubmissions:
    """Shows the bulk items in the document as a list of
    ``MatchSubmissionIn``, while the body takes any JSON value per item."""

    def __get_pydantic_json_schema__(
        self, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        shown = handler(TypeAdapter(list[MatchSubmissionIn]).core_schema)
        return {**shown, "minItems": 1, "maxItems": PARTNER_BULK_MAX}


# Each item is read on its own (``MatchSubmissionIn.model_validate``), so
# one malformed item fails only itself: the body takes any JSON value per
# item, and the document shows the format each item must follow.
BulkMatches = Annotated[list[Any], BeforeValidator(_bulk_count), _ShownAsSubmissions()]


class PartnerBulkSubmissionIn(Schema):
    """A bulk request: from 1 to 100 matches, each in the open
    submission format, version 1."""

    matches: BulkMatches


class BulkSucceededOut(Schema):
    """One match a bulk request recorded: the partner's identifier and
    the new match's OPEN Code. Read it back with the match reads."""

    external_id: str
    code: str


class PartnerBulkSubmissionOut(Schema):
    """A bulk request's result: each match recorded, and each one that
    was not, both in request order."""

    succeeded: list[BulkSucceededOut]
    failed: list[SubmissionFailureOut]


class BulkCheckPassedOut(Schema):
    """One match a bulk check found no reason to refuse: the partner's
    identifier. A pass is advisory: the submission's own answer counts."""

    external_id: str


class PartnerBulkCheckOut(Schema):
    """A bulk check's result (#296): each match that would be recorded
    now, and each one that would not, with the reason a bulk request
    gives, both in request order."""

    passed: list[BulkCheckPassedOut]
    failed: list[SubmissionFailureOut]
