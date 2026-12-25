"""The API's request and response schemas for Matches (issue #31).

A Match in a response names each participant by display name and OPEN
Code, whatever that player's own Privacy Settings. The one exception is a
participant whose Account is inactive: ADR 0002 shows a Player's name only
while their Account is active, so they show with no code, as "Deleted
player" when Account deletion cleared the Account and as "Inactive
player" otherwise (ADR 0139), unless the viewer is that participant's own
Account.

No schema here carries a row id, the submitting Account, a flag, or any
personal field other than a display name. A match names its Event (OPEN
Code and name), the Event's Organizer by OPEN Code only, never its name,
and its Club (OPEN Code and name), for any viewer who gets the match
(#302). A direct match (no Event, sent by a Partner Application, ADR
0128) names that application, by its name only, never its ``client_id``
(#561).
Confirmation state shows only as values derived for the viewer (issue
#193): their own team, their own latest decision, and, for a
participant, whether each team has a confirmation.
No confirmation row is shown, and nothing names who confirmed or
disputed, though a participant can sometimes infer it (ADR 0015).
"""

import unicodedata
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Any

from django.db.models import (
    Case,
    CharField,
    F,
    Func,
    IntegerField,
    JSONField,
    Prefetch,
    QuerySet,
    Value,
    When,
)
from ninja import Schema
from pydantic import AfterValidator, BeforeValidator, Field
from pydantic_core import PydanticCustomError

from apps.accounts.deleted import DELETED_PLAYER_NAME, is_deleted_email
from apps.matches.models import (
    BestOf,
    BulkVoidRun,
    ConfirmationDecision,
    Game,
    GameTarget,
    Match,
    MatchConfirmation,
    MatchFormat,
    MatchParticipant,
    MatchStatus,
    ResultsFile,
    ResultsFileStatus,
    ScoringType,
    Team,
    VoidDispute,
    VoidDisputeOutcome,
    WinBy,
    direct_match_q,
)
from apps.matches.permissions import void_disputable_until
from apps.matches.results_files import ResultRow, ResultsPreview
from apps.matches.workflow import (
    MyMatchState,
    can_dispute,
    can_withdraw_dispute,
    corrected_versions,
    dispute_opener_annotation,
    open_disputes_of,
    submission_batch_matches,
    viewer_player_id,
    viewer_state,
    void_dispute_annotations,
    void_dispute_ends_on,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

    from apps.players.models import Player

# A player whose Account is inactive but was not deleted: staff turned it
# off (ADR 0139). A deleted one shows as ``DELETED_PLAYER_NAME``.
INACTIVE_PLAYER_NAME = "Inactive player"

# Generous caps, well above what ``validate_match`` allows, so an ordinary
# mistake still gets its message. They only stop a huge body from making
# the view normalize and look up thousands of codes.
MAX_TEAM_ENTRIES = 10
MAX_GAME_ENTRIES = 20


def _at_most(limit: int, message: str) -> Callable[[object], object]:
    """A check that refuses a list longer than ``limit`` with fixed text.

    It runs before the items are parsed. Pydantic's own ``too_long``
    message names the list's length, which the client sent, so it is
    replaced.
    """

    def check(value: object) -> object:
        if isinstance(value, list | tuple) and len(value) > limit:
            raise PydanticCustomError("too_long", message)
        return value

    return check


TeamCodes = Annotated[
    list[str],
    BeforeValidator(
        _at_most(
            MAX_TEAM_ENTRIES, f"Enter at most {MAX_TEAM_ENTRIES} players for a team."
        )
    ),
    Field(json_schema_extra={"maxItems": MAX_TEAM_ENTRIES}),
]


class GameScoreIn(Schema):
    """One game's score: the points each team won."""

    team_a: int
    team_b: int


GameScores = Annotated[
    list[GameScoreIn],
    BeforeValidator(
        _at_most(MAX_GAME_ENTRIES, f"Enter at most {MAX_GAME_ENTRIES} games.")
    ),
    Field(json_schema_extra={"maxItems": MAX_GAME_ENTRIES}),
]


# The age limit on a new match's date played, and on a correction that
# changes it (#594, ADR 0133). The partner schemas share these.
PLAYED_ON_DESCRIPTION = (
    "The date played. A match played more than 30 days before today is "
    "refused (`too_old`), with or without an Event, and so is one in the "
    "future (`future_date`). The 30 days are counted in UTC days."
)
CORRECTED_PLAYED_ON_DESCRIPTION = (
    "The date played. The match's own date is always accepted, however old. "
    "A changed date is refused (`too_old`) when it is more than 30 days, "
    "counted in UTC days, before the day the match was recorded. When the match is "
    "itself a correction, that is the day the first match it goes back to "
    "was recorded."
)


class MatchCreateIn(Schema):
    """A player's own match submission.

    The field names are ``validate_match``'s argument names, so its issues
    name the request fields. A missing game target means 11, a missing
    scoring type means side-out, a missing win-by means 2, a missing score
    cap means none, and a missing best-of is inferred from the games. Each team takes at most ``MAX_TEAM_ENTRIES`` codes and the
    games at most ``MAX_GAME_ENTRIES`` scores.
    """

    format: MatchFormat
    played_on: date = Field(description=PLAYED_ON_DESCRIPTION)
    team_a: TeamCodes
    team_b: TeamCodes
    games: GameScores
    best_of: BestOf | None = None
    scoring_type: ScoringType | None = None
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


MAX_SEPARATE_FROM = 10

SeparateFrom = Annotated[
    list[Annotated[str, Field(max_length=64)]],
    BeforeValidator(
        _at_most(MAX_SEPARATE_FROM, f"Enter at most {MAX_SEPARATE_FROM} matches.")
    ),
    Field(json_schema_extra={"maxItems": MAX_SEPARATE_FROM}),
]


class MatchSubmitIn(MatchCreateIn):
    """A player's own new match, as ``create_match`` takes it: the match,
    and which reported matches it is not (#712)."""

    separate_from: SeparateFrom = Field(
        default=[],
        description=(
            "The codes of the matches players already reported that this is "
            "another match than, when the same two teams played more than "
            "once on one day. Name every one with the same scores: the 409 "
            "`duplicate_match` gives the code of the one it repeats as "
            "`existing_code`. Ask the player first. A retry sends the same "
            "codes as the first try: never add one without asking the "
            "player. While a named report is disputed, the new match is "
            "held with it. A code that is not a player's report of these teams on "
            "this date has no effect. A match an organizer or an app "
            "recorded cannot be named."
        ),
    )


class MatchCorrectionIn(MatchCreateIn):
    """A player's correction of a self-reported match (#267).

    The same fields as a submission. The teams must be the match's own two
    teams, in either order. A missing game target, scoring type, or
    win-by is the corrected match's, and so is a score cap left out (send
    null to remove it). A missing best-of is inferred from the games.
    """

    played_on: date = Field(description=CORRECTED_PLAYED_ON_DESCRIPTION)


MAX_REASON_LENGTH = 1000
# Control characters and lone surrogates, as Player search refuses them.
# Postgres refuses a NUL in text, which would be a 500. A typed reason may
# hold line breaks and tabs.
_REASON_REFUSED_CATEGORIES = frozenset({"Cc", "Cs"})
_REASON_ALLOWED_CONTROLS = frozenset({"\n", "\r", "\t"})


def _reason(value: object) -> object:
    """Refuse a blank, overlong, or control-character reason with fixed text.

    The messages never repeat the value: a reason is free text, and the
    422 response returns each message to the client.
    """
    if isinstance(value, str):
        if any(
            unicodedata.category(char) in _REASON_REFUSED_CATEGORIES
            and char not in _REASON_ALLOWED_CONTROLS
            for char in value
        ):
            raise PydanticCustomError(
                "invalid", "The reason has a character not allowed."
            )
        if not value.strip():
            raise PydanticCustomError("blank", "Give a reason.")
        if len(value) > MAX_REASON_LENGTH:
            raise PydanticCustomError(
                "too_long",
                f"Enter a reason of at most {MAX_REASON_LENGTH} characters.",
            )
    return value


ReasonText = Annotated[
    str,
    AfterValidator(_reason),
    Field(json_schema_extra={"minLength": 1, "maxLength": MAX_REASON_LENGTH}),
]


class DisputeOutcome(StrEnum):
    """How the Event's Organizer settles a dispute."""

    CONFIRMED = "confirmed"
    VOIDED = "voided"


class VoidResolution(StrEnum):
    """How the Event's Organizer settles the dispute of its void, other
    than with a corrected match."""

    RESTORED = "restored"
    UPHELD = "upheld"


class VoidDisputeResolutionIn(Schema):
    """The Organizer's decision on a disputed void, and why.

    The reason is stored in the match's audit log, which cannot be
    erased, so it should not name a player.
    """

    outcome: VoidResolution
    reason: ReasonText


class DisputeResolutionIn(Schema):
    """The Organizer's decision on a disputed match, and why.

    The reason is stored in the match's audit log, which cannot be
    erased, so it should not name a player.
    """

    outcome: DisputeOutcome
    reason: ReasonText


class DisputeCorrectionIn(MatchCreateIn):
    """The Organizer's correction of a disputed match, and why.

    The fields are ``create_match``'s, except that a scoring type, game
    target, win-by, or score cap left out is the disputed match's (send a
    null score cap to remove it); a missing best-of is inferred from the
    games. The reason is stored in the match's audit log, which
    cannot be erased, so it should not name a player.
    """

    played_on: date = Field(description=CORRECTED_PLAYED_ON_DESCRIPTION)

    reason: ReasonText


class MatchVoidIn(Schema):
    """Why the Organizer voids its Event's match (#566). The reason is
    stored in the match's audit log, which cannot be erased, so it should
    not name a player."""

    reason: ReasonText


class ResultsFileVoidIn(Schema):
    """Why the Organizer voids every match of its results file (#761). The
    reason is stored in the audit log of each match, which cannot be
    erased, so it should not name a player."""

    reason: ReasonText


class ParticipantOut(Schema):
    """A player in a match. ``code`` is null for a player whose account was
    deleted, shown as "Deleted player", and for one whose account is
    inactive, shown as "Inactive player"."""

    code: str | None
    display_name: str


class GameOut(Schema):
    """One game's number and the points each team won."""

    number: int
    team_a: int
    team_b: int


class MyDecision(StrEnum):
    """The viewer's own latest decision on a match."""

    CONFIRM = "confirm"
    DISPUTE = "dispute"
    WITHDRAW = "withdraw"
    NONE = "none"


class TeamConfirmationsOut(Schema):
    """Whether a player on each team has confirmed the match."""

    a: bool
    b: bool


class MatchEventOut(Schema):
    """The Event a match was recorded under.

    ``organizer`` is the Event's Organizer's OPEN Code, the value
    ``report_organizer`` (``POST /api/v1/organizers/{code}/reports``)
    takes, which accepts it only while the Organizer is verified. The
    Organizer's name is never shown, since it may be a person's name.
    """

    code: str
    name: str
    organizer: str


class MatchClubOut(Schema):
    """The Club a match names: its OPEN Code and name."""

    code: str
    name: str


class MatchAppOut(Schema):
    """The app that sent a direct match, by its current name.

    ``name`` is plain text the app's owner chose: show it as text, never
    as markup. It is empty only when staff cleared it.
    """

    name: str


class MyVoidDispute(StrEnum):
    """Your own dispute of an organizer's void of a match you played in."""

    # You have not disputed it, or you did not play in the match.
    NONE = "none"
    OPEN = "open"
    WITHDRAWN = "withdrawn"
    # It ended without your withdrawing it: ``outcome`` says how.
    CLOSED = "closed"


class VoidDisputeResult(StrEnum):
    """How the players' dispute of an organizer's void ended."""

    UPHELD = "upheld"
    RESTORED = "restored"
    CORRECTED = "corrected"
    EXPIRED = "expired"


class VoidDisputeOut(Schema):
    """The players' dispute of the organizer's void of a match (#586).

    It never says which players disputed the void, only whether you did.
    """

    open: bool = Field(
        description=(
            "Whether a player's dispute of the void is open. The match stays "
            "voided meanwhile."
        )
    )
    ends_on: date | None = Field(
        description=(
            "The date (UTC) an open dispute ends by itself when nobody "
            "settles it; the void then stands. Null when none is open."
        )
    )
    can_dispute_until: date | None = Field(
        description=(
            "The last date (UTC) you can dispute the void. Null when you "
            "cannot: you did not play in the match, you disputed the void "
            "already, the time is over, or a dispute of it was settled."
        )
    )
    my_dispute: MyVoidDispute
    outcome: VoidDisputeResult | None = Field(
        description=(
            "How the dispute ended, for every player: the organizer upheld "
            "the void, restored the match or corrected it (each as a new "
            "confirmed match), or nobody settled it in time. Null while it "
            "is open, when nobody disputed the void, and when every player "
            "withdrew."
        )
    )


class MatchOut(Schema):
    """A match, its teams, and its games, as the signed-in Account sees it.

    ``my_team`` is the viewer's own team, null when the viewer's Player did
    not play in the match. ``my_decision`` is the latest confirm, dispute,
    or withdraw this player recorded on the match, ``none`` when they
    recorded none or did not play. A repeated decision is not recorded
    again, so confirming again after a dispute that the Event's verified
    organizer resolved still shows ``dispute``. An organizer's confirmation is not a player
    decision: a player who confirms as a member of the match's Event
    Organizer still shows ``none``. For a participant, ``confirmed_by_team``
    says whether a player on each team recorded a confirmation (a dispute is
    not a confirmation); it is null for anyone else. A confirmation still
    shows in ``confirmed_by_team`` after the same player disputes, and
    after they withdraw that dispute, since a recorded decision is never
    removed: a player who confirmed, disputed, then withdrew shows
    ``withdraw`` while their confirmation stays in ``confirmed_by_team``.
    It counts player confirmations only: a match confirmed by an organizer,
    a match an app sent with no Event, one a moderator released, or a
    correction, can be confirmed with both false, so read ``status`` for whether the match is confirmed. ``created_at`` is when the match was submitted.
    ``event`` is the Event the match was recorded under, null for a match
    with none, and ``club`` the match's own Club, null for a match with
    none. ``sent_by_app`` is the app that sent a match with no Event
    ("Sent by [name]"), whatever the app's approval is now. It is null for
    every other match: one with an Event, even when an app sent it, and one
    the players reported themselves, which is the only match whose
    ``event``, ``club``, and ``sent_by_app`` are all null.
    ``viewer_state`` is the match's one state from the viewer's
    side, null when the viewer's Player did not play in it.
    ``void_dispute`` is the players' dispute of the organizer's void.
    ``another_match`` is what the reporting player said about it.
    """

    code: str
    status: MatchStatus
    format: MatchFormat
    played_on: date
    best_of: BestOf
    scoring_type: ScoringType
    game_target: GameTarget
    win_by: WinBy
    score_cap: int | None
    team_a: list[ParticipantOut]
    team_b: list[ParticipantOut]
    games: list[GameOut]
    my_team: Team | None
    my_decision: MyDecision
    confirmed_by_team: TeamConfirmationsOut | None
    event: MatchEventOut | None
    club: MatchClubOut | None
    sent_by_app: MatchAppOut | None
    created_at: datetime
    another_match: bool = Field(
        description=(
            "The player who reported this match said it is another match "
            "than one already reported for the same teams and date "
            "(separate_from). Show it to the other team before they "
            "confirm. Always false for a match an organizer or an app sent."
        )
    )
    viewer_state: MyMatchState | None = Field(
        description=(
            "The match's one state from your side, null when you did not "
            "play in it. When the match is in several states, the first of "
            "these wins: voided, disputed, needs-you (pending, or a confirmed "
            "self-reported match that is rated only once each team has "
            "confirmed it, and nobody on your team has confirmed it, or held "
            "as a possible duplicate and nobody on your team has vouched for "
            "it), on-hold (held, "
            "and your team or the app that sent it has vouched, or your "
            "team cannot vouch), waiting (pending, "
            "your team confirmed it, the other team has not), confirmed. "
            "list_my_matches' show filter lists a match only under this "
            "value."
        )
    )
    void_dispute: VoidDisputeOut | None = Field(
        description=(
            "The dispute of the organizer's void, for a match the event's "
            "organizer voided itself. Null for any other match, and when you "
            "neither played in it nor can settle the dispute."
        )
    )
    can_dispute: bool = Field(
        description=(
            "Whether you can dispute this match now (dispute_match). False "
            "when you did not play in it, when it is voided, and when you "
            "disputed it before: each player can dispute a match once, and a "
            "dispute you withdrew or the organizer settled counts. It does "
            "not cover disputing an organizer's void: for that, read "
            "void_dispute."
        )
    )
    can_withdraw_dispute: bool = Field(
        description=(
            "Whether you have an open dispute of this match that you can "
            "withdraw now (withdraw_match_dispute). False when you did not "
            "play in it, when you have not disputed it, and when your dispute "
            "was withdrawn or settled, even while another player's dispute is "
            "open."
        )
    )


def with_match_details(
    queryset: QuerySet[Match], viewer: "_User | None"
) -> QuerySet[Match]:
    """Prefetch what ``match_out`` reads, in a fixed number of queries,
    and annotate each match's ``viewer_state``, and what its
    ``void_dispute`` needs, for ``viewer`` in SQL, and the Player who
    began its open dispute (``dispute_opener_id``).

    ``sending_app_name`` is the sending application's name on a direct
    match, null on any other. It is an annotation, not a loaded
    application, so no client secret is ever read.

    Reads the viewer's Player id here, one query, before the list runs."""
    participants = MatchParticipant.objects.select_related("player__account")
    confirmations = MatchConfirmation.objects.order_by("pk")
    return (
        queryset.annotate(
            viewer_state=viewer_state(viewer_player_id(viewer)),
            **void_dispute_annotations(viewer),
            dispute_opener_id=dispute_opener_annotation(),
        )
        .annotate(
            sending_app_name=Case(
                When(direct_match_q(), then=F("submitted_by_application__name")),
                default=None,
                output_field=CharField(),
            )
        )
        .select_related("event__organizer", "club")
        .prefetch_related(
            Prefetch("participants", queryset=participants.order_by("pk"))
        )
        .prefetch_related(
            Prefetch("games", queryset=Game.objects.order_by("game_number"))
        )
        .prefetch_related(Prefetch("confirmations", queryset=confirmations))
        .prefetch_related(
            Prefetch("void_disputes", queryset=VoidDispute.objects.order_by("pk"))
        )
    )


def hidden_from(
    *, account_id: int, account_active: bool, viewer: "_User | None"
) -> bool:
    """True when ``viewer`` sees a player with no name and no code.

    That is a player whose Account is inactive, unless the viewer is that
    Account (ADR 0002, ADR 0015). ``hidden_player_name`` is what they see
    instead.
    """
    is_viewer = viewer is not None and viewer.pk == account_id
    return not account_active and not is_viewer


def hidden_player_name(account_email: str) -> str:
    """What a player ``hidden_from`` a viewer is called (ADR 0139).

    Read from the Account's email, where a deletion leaves its
    placeholder, never from the stored display name. Call it only for an
    inactive Account. The email itself never reaches a response.
    """
    if is_deleted_email(account_email):
        return DELETED_PLAYER_NAME
    return INACTIVE_PLAYER_NAME


def player_out(player: "Player", viewer: "_User | None") -> ParticipantOut:
    """``player`` as ``viewer`` may see them in a match."""
    if hidden_from(
        account_id=player.account_id,
        account_active=player.account.is_active,
        viewer=viewer,
    ):
        return ParticipantOut(
            code=None, display_name=hidden_player_name(player.account.email)
        )
    return ParticipantOut(code=player.public_code, display_name=player.display_name)


def _participant_out(
    participant: MatchParticipant, viewer: "_User | None"
) -> ParticipantOut:
    return player_out(participant.player, viewer)


def _own_participant(
    participants: list[MatchParticipant], viewer: "_User | None"
) -> MatchParticipant | None:
    """The viewer's own row, None when their Player did not play."""
    return next(
        (
            p
            for p in participants
            if viewer is not None and p.player.account_id == viewer.pk
        ),
        None,
    )


def _dispute_fields(
    match: Match,
    own: MatchParticipant | None,
    confirmations: list[MatchConfirmation],
) -> tuple[bool, bool]:
    """Whether the viewer can dispute the match, and withdraw a dispute.

    The workflow's own rules (#619), so the app offers only what
    ``dispute_match`` and ``withdraw_dispute`` would do. They still decide
    when the player acts.
    """
    if own is None:
        return False, False
    opener_id: int | None = match.dispute_opener_id  # type: ignore[attr-defined]
    return (
        can_dispute(match.status, own.player_id, confirmations),
        can_withdraw_dispute(
            match.status, own.player_id, open_disputes_of(confirmations, opener_id)
        ),
    )


def _viewer_fields(
    participants: list[MatchParticipant],
    confirmations: list[MatchConfirmation],
    own: MatchParticipant | None,
) -> tuple[Team | None, MyDecision, TeamConfirmationsOut | None]:
    """The viewer's team, latest decision, and each team's confirmation.

    A viewer whose Player did not play in the match gets no team, no
    decision, and no team confirmations. The confirmations are in
    insertion order, so the viewer's last row is their latest decision.
    """
    if own is None:
        return None, MyDecision.NONE, None
    decision = MyDecision.NONE
    for row in confirmations:
        if row.player_id == own.player_id:
            decision = MyDecision(row.decision)
    team_of = {p.player_id: p.team for p in participants}
    confirmed = {
        team_of.get(row.player_id)
        for row in confirmations
        if row.decision == ConfirmationDecision.CONFIRM
    }
    return (
        Team(own.team),
        decision,
        TeamConfirmationsOut(a=Team.A in confirmed, b=Team.B in confirmed),
    )


def _void_dispute_out(
    match: Match, own: MatchParticipant | None
) -> VoidDisputeOut | None:
    """The dispute of the Organizer's void as the viewer sees it (#586).

    Shown to a player of the match and to a member who may settle it, for
    a void ``with_match_details`` found to be the Organizer's own.
    """
    voided_at: datetime | None = match.organizer_voided_at  # type: ignore[attr-defined]
    if voided_at is None:
        return None
    own_id = None if own is None else own.player_id
    if own_id is None and not match.viewer_settles_void:  # type: ignore[attr-defined]
        return None
    rows = list(match.void_disputes.all())
    open_rows = [row for row in rows if not row.outcome]
    # Every dispute open when the case ended has the same outcome.
    ended = next(
        (
            VoidDisputeResult(row.outcome)
            for row in rows
            if row.outcome not in ("", VoidDisputeOutcome.WITHDRAWN)
        ),
        None,
    )
    mine = next((row for row in rows if row.player_id == own_id), None)
    if mine is None:
        my_dispute = MyVoidDispute.NONE
    elif not mine.outcome:
        my_dispute = MyVoidDispute.OPEN
    elif mine.outcome == VoidDisputeOutcome.WITHDRAWN:
        my_dispute = MyVoidDispute.WITHDRAWN
    else:
        my_dispute = MyVoidDispute.CLOSED
    until = void_disputable_until(voided_at)
    can_dispute = (
        own_id is not None
        and mine is None
        and ended is None
        and datetime.now(UTC).date() <= until
    )
    return VoidDisputeOut(
        open=bool(open_rows),
        ends_on=void_dispute_ends_on(open_rows[0].created_at) if open_rows else None,
        can_dispute_until=until if can_dispute else None,
        my_dispute=my_dispute,
        outcome=ended,
    )


def _event_out(match: Match) -> MatchEventOut | None:
    event = match.event
    if event is None:
        return None
    return MatchEventOut(
        code=event.public_code, name=event.name, organizer=event.organizer.public_code
    )


def _club_out(match: Match) -> MatchClubOut | None:
    club = match.club
    if club is None:
        return None
    return MatchClubOut(code=club.public_code, name=club.name)


def _app_out(match: Match) -> MatchAppOut | None:
    # Set by ``with_match_details``, as ``viewer_state`` is. A blank name
    # is still an app: null would say the players reported the match.
    name: str | None = match.sending_app_name  # type: ignore[attr-defined]
    return None if name is None else MatchAppOut(name=name)


def match_out(match: Match, viewer: "_User | None") -> MatchOut:
    """The response for ``match`` as ``viewer`` sees it.

    Reads the participants, their players and Accounts, the games, the
    confirmations, the void disputes, the Event, its Organizer, and the
    Club, and the annotations, so load the match through
    ``with_match_details`` for the same ``viewer`` first.
    """
    # Set by ``with_match_details``; a match loaded without it has none,
    # and reading it then raises rather than guessing a state.
    state: str | None = match.viewer_state  # type: ignore[attr-defined]
    participants = list(match.participants.all())
    confirmations = list(match.confirmations.all())
    own = _own_participant(participants, viewer)
    my_team, my_decision, confirmed_by_team = _viewer_fields(
        participants, confirmations, own
    )
    disputable, withdrawable = _dispute_fields(match, own, confirmations)
    return MatchOut(
        code=match.public_code,
        status=MatchStatus(match.status),
        format=MatchFormat(match.format),
        played_on=match.played_on,
        best_of=BestOf(match.best_of),
        scoring_type=ScoringType(match.scoring_type),
        game_target=GameTarget(match.game_target),
        win_by=WinBy(match.win_by),
        score_cap=match.score_cap,
        team_a=[_participant_out(p, viewer) for p in participants if p.team == Team.A],
        team_b=[_participant_out(p, viewer) for p in participants if p.team == Team.B],
        games=[
            GameOut(number=g.game_number, team_a=g.team_a_score, team_b=g.team_b_score)
            for g in match.games.all()
        ],
        my_team=my_team,
        my_decision=my_decision,
        confirmed_by_team=confirmed_by_team,
        event=_event_out(match),
        club=_club_out(match),
        sent_by_app=_app_out(match),
        created_at=match.created_at,
        another_match=match.another_match,
        viewer_state=None if state is None else MyMatchState(state),
        void_dispute=_void_dispute_out(match, own),
        can_dispute=disputable,
        can_withdraw_dispute=withdrawable,
    )


class EventMatchOut(MatchOut):
    """A match of the Organizer's Event, as ``list_event_matches`` shows it
    (#566): ``MatchOut``, ``results_file``, the OPEN Code of the CSV
    results file that recorded it, null for any other match, and
    ``event_label`` (#762), its label, empty when it has none."""

    results_file: str | None
    event_label: str = Field(
        description=(
            "The match's label, such as a round, from the event column of a "
            "results file or from the app that sent the match. Empty when "
            "there is none."
        )
    )


def with_event_match_details(
    queryset: QuerySet[Match], viewer: "_User | None"
) -> QuerySet[Match]:
    """``with_match_details`` plus each match's Results File, through its
    Submission Batch, in the same query. Only its code is used: the raw
    file and the report are never read."""
    return (
        with_match_details(queryset, viewer)
        .select_related("submission_batch__results_file")
        .defer(
            "submission_batch__results_file__content",
            "submission_batch__results_file__report",
        )
    )


def event_match_out(match: Match, viewer: "_User | None") -> EventMatchOut:
    """``match`` as ``EventMatchOut``. Load it through
    ``with_event_match_details`` for the same ``viewer`` first: this runs
    no query."""
    results_file: str | None = None
    batch = match.submission_batch
    if batch is not None:
        try:
            results_file = batch.results_file.public_code
        except ResultsFile.DoesNotExist:
            # A partner's bulk request has a batch and no file.
            results_file = None
    return EventMatchOut(
        **dict(match_out(match, viewer)),
        results_file=results_file,
        event_label=match.event_label,
    )


class HoldOut(Schema):
    """A held match the signed-in Account may vouch for (#270, ADR 0034).

    ``match`` is the match as the Account sees it. The other match of each
    possible duplicate flag that holds it is never named. ``vouched`` is
    true when the Account's own level has vouched for this match on every
    open flag that holds it: for an Event match, its organizer; for a
    match with no Event, a player on the Account's team, or the app that
    sent it.
    """

    match: MatchOut
    vouched: bool


# CSV results files (#71)


class ResultsIssueOut(Schema):
    """One issue or warning on a row: the columns it concerns (canonical
    names such as ``playerB1Id``, empty for the whole row), a code, and a
    fixed message. Never a cell value."""

    columns: list[str]
    code: str
    message: str


class ResultsRowOut(Schema):
    """One match row's result. ``row`` is the CSV record number and
    ``sequence`` the row's place among the match rows. ``match`` is the
    Match's OPEN Code: the recorded match, the row's match that was voided
    later (issue code ``voided``), or, for a duplicate, the earlier match
    when the uploader may know it. In a preview ``match`` is null for a
    ``recorded`` row, and for a duplicate of a match that an earlier row of
    the file would add: those matches do not exist."""

    row: int
    sequence: int
    result: ResultRow
    match: str | None
    issues: list[ResultsIssueOut]
    warnings: list[ResultsIssueOut]


class ResultsFileOut(Schema):
    """An uploaded results file and its report.

    ``status`` is ``pending``, ``done``, or ``failed``. ``error`` is the
    code of a file that failed as a whole (``not_utf8``, ``malformed``,
    ``bad_header``, ``no_rows``, ``too_many_rows``, ``expired``, or
    ``voided``: the Event's organizer or a moderator voided the upload's
    matches while it was still pending), else null.
    ``rows`` holds the rows processed so far: a file that failed partway
    keeps them.
    """

    code: str
    event: str
    status: ResultsFileStatus
    error: str | None
    game_target: int
    win_by: int
    score_cap: int | None
    location: str
    created_at: datetime
    processed_at: datetime | None
    recorded: int
    duplicates: int
    failed: int
    rows: list[ResultsRowOut]


class ResultsPreviewOut(Schema):
    """What uploading a results file would report now. Nothing is stored.

    The fields are as in ``ResultsFileOut``. ``recorded`` counts the rows
    whose match would be recorded, and such a row's ``match`` is null.
    ``error`` is the code of a file that would fail as a whole
    (``not_utf8``, ``malformed``, ``bad_header``, ``no_rows``, or
    ``too_many_rows``), with no rows, else null.
    """

    error: str | None
    recorded: int
    duplicates: int
    failed: int
    rows: list[ResultsRowOut]


def _counted_rows(report: Sequence[object]) -> dict[str, Any]:
    """A stored report's rows and how many had each result, as fields."""
    rows = [ResultsRowOut.model_validate(row) for row in report]
    counts = Counter(row.result for row in rows)
    return {
        "recorded": counts[ResultRow.RECORDED],
        "duplicates": counts[ResultRow.DUPLICATE],
        "failed": counts[ResultRow.FAILED],
        "rows": rows,
    }


def results_preview_out(preview: ResultsPreview) -> ResultsPreviewOut:
    return ResultsPreviewOut(
        error=preview.error_code or None, **_counted_rows(preview.report)
    )


def results_file_out(results_file: ResultsFile) -> ResultsFileOut:
    """``results_file`` for the API. Load it with its batch's Event."""
    event = results_file.submission_batch.event
    return ResultsFileOut(
        code=results_file.public_code,
        event=event.public_code if event is not None else "",
        status=ResultsFileStatus(results_file.status),
        error=results_file.error_code or None,
        game_target=results_file.game_target,
        win_by=results_file.win_by,
        score_cap=results_file.score_cap,
        location=results_file.location,
        created_at=results_file.created_at,
        processed_at=results_file.processed_at,
        **_counted_rows(results_file.report),
    )


class ResultsFileSummaryOut(Schema):
    """A results file of the Organizer's Event, without its rows (#762).

    ``status``, ``error``, and the counts are as in ``ResultsFileOut``: a
    pending file counts the rows processed so far. ``can_read_report`` is
    true when the signed-in Account uploaded the file: only its uploader
    reads the report (``get_results_file``). The uploader is never named.
    """

    code: str
    status: ResultsFileStatus
    error: str | None
    created_at: datetime
    processed_at: datetime | None
    recorded: int
    duplicates: int
    failed: int
    can_read_report: bool


class ResultsFileVoidStatus(StrEnum):
    """Whether an Organizer's void of a results file is still going."""

    RUNNING = "running"
    FINISHED = "finished"


class ResultsFileVoidOut(Schema):
    """How far an Organizer's void of one of its results files is (#761).

    ``total`` is how many matches the file had recorded when the void was
    asked for. Each of them ends in one of the three counts: ``voided`` by
    this void, ``already_voided`` before it reached them, or ``refused``
    because the rules do not let this member void them. The counts grow
    while ``status`` is ``running``. ``corrected_matches`` holds the OPEN
    Codes of the matches that replaced a voided one of the file and were
    not voided with it. Neither the reason nor who asked is shown.
    """

    results_file: str
    status: ResultsFileVoidStatus
    total: int
    voided: int
    already_voided: int
    refused: int
    corrected_matches: list[str]
    created_at: datetime
    finished_at: datetime | None


def results_file_void_out(
    results_file: ResultsFile, run: BulkVoidRun
) -> ResultsFileVoidOut:
    """An Organizer's ``run`` on ``results_file`` for the API. Load the
    file with its Submission Batch."""
    batch = results_file.submission_batch
    corrected = (
        corrected_versions(batch.pk, batch.event_id)
        if batch.event_id is not None
        else []
    )
    return ResultsFileVoidOut(
        results_file=results_file.public_code,
        status=(
            ResultsFileVoidStatus.RUNNING
            if run.finished_at is None
            else ResultsFileVoidStatus.FINISHED
        ),
        total=submission_batch_matches(batch).filter(pk__lte=run.last_match_id).count(),
        voided=run.voided,
        already_voided=run.skipped,
        refused=run.refused,
        corrected_matches=[match.public_code for match in corrected],
        created_at=run.created_at,
        finished_at=run.finished_at,
    )


def _rows_with(result: ResultRow) -> Func:
    """How many rows of a Results File's report have ``result``, in SQL."""
    rows = Func(
        F("report"),
        Value(f'$[*] ? (@.result == "{result.value}")'),
        function="jsonb_path_query_array",
        # The cast is the path's, the last argument.
        template="%(function)s(%(expressions)s::jsonpath)",
        output_field=JSONField(),
    )
    return Func(rows, function="jsonb_array_length", output_field=IntegerField())


def with_results_file_counts(
    queryset: QuerySet[ResultsFile],
) -> QuerySet[ResultsFile]:
    """Load what ``results_file_summary_out`` reads, in one query. The rows
    are counted in SQL: the raw file and the report are never loaded."""
    return (
        queryset.annotate(
            recorded_rows=_rows_with(ResultRow.RECORDED),
            duplicate_rows=_rows_with(ResultRow.DUPLICATE),
            failed_rows=_rows_with(ResultRow.FAILED),
        )
        .select_related("submission_batch")
        .defer("content", "report")
    )


def results_file_summary_out(
    results_file: ResultsFile, viewer: "_User"
) -> ResultsFileSummaryOut:
    """``results_file`` as ``viewer`` sees it in a list. Load it through
    ``with_results_file_counts`` first: this runs no query."""
    return ResultsFileSummaryOut(
        code=results_file.public_code,
        status=ResultsFileStatus(results_file.status),
        error=results_file.error_code or None,
        created_at=results_file.created_at,
        processed_at=results_file.processed_at,
        recorded=results_file.recorded_rows,  # type: ignore[attr-defined]
        duplicates=results_file.duplicate_rows,  # type: ignore[attr-defined]
        failed=results_file.failed_rows,  # type: ignore[attr-defined]
        can_read_report=(
            results_file.submission_batch.submitted_by_user_id == viewer.pk
        ),
    )
