"""Builders for the engine adapter tests. Made-up data only.

``saved_match`` inserts a Match with chosen players, gender divisions,
games, status, and confirmations, through the factories. It returns the
Match fetched again, with nothing prefetched, and its players by team.
``varied_ledger`` inserts a small ledger with most cases a rating update has.
"""

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta

from apps.clubs.tests.factories import verified_organizer
from apps.events.models import Event, EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    BestOf,
    ConfirmationDecision,
    Game,
    GameTarget,
    Match,
    MatchConfirmation,
    MatchFormat,
    MatchParticipant,
    MatchStatus,
    RatingFormat,
    ScoringType,
    Team,
)
from apps.matches.services import derive_rating_format
from apps.matches.tests.factories import MatchFactory, raw_update
from apps.players.models import GenderDivision, Player
from apps.players.tests.factories import PlayerFactory

PLAYED_ON = date(2026, 3, 1)
THREE_GAMES = ((11, 5), (8, 11), (11, 9))

# Two players on each team, one of each division.
MIXED = {
    Team.A: (GenderDivision.MENS, GenderDivision.WOMENS),
    Team.B: (GenderDivision.WOMENS, GenderDivision.MENS),
}
MENS_SINGLES = {Team.A: (GenderDivision.MENS,), Team.B: (GenderDivision.MENS,)}


def _player(division: str) -> Player:
    if division:
        player: Player = PlayerFactory.create(gender_division=division)
        return player
    # A removed division (#190, #116): new Players always have one, so the
    # test clears it the way a removal would.
    player = PlayerFactory.create()
    Player.objects.filter(pk=player.pk).update(gender_division="")
    player.refresh_from_db()
    return player


def saved_match(
    *,
    match_format: str = MatchFormat.DOUBLES,
    divisions: Mapping[Team, Sequence[str]] | None = None,
    games: Sequence[tuple[int, int]] = THREE_GAMES,
    best_of: int = BestOf.THREE,
    game_target: int = GameTarget.ELEVEN,
    scoring_type: str = ScoringType.SIDE_OUT,
    event: Event | None = None,
    status: str = MatchStatus.CONFIRMED,
    confirm: Sequence[tuple[Team, int]] = (),
    dispute: Sequence[tuple[Team, int]] = (),
    played_on: date = PLAYED_ON,
    played_at: datetime | None = None,
    played_at_utc_offset: int | None = None,
    sequence: int = 0,
    players: Mapping[Team, Sequence[Player]] | None = None,
    **extra: object,
) -> tuple[Match, dict[Team, list[Player]]]:
    """Insert a Match and return it fetched again, with its players by team.

    ``divisions`` gives each team's players' gender divisions ("" for a
    removed one); by default each team is one men's and one women's player
    in doubles, and a men's player in singles. ``confirm`` and ``dispute``
    name players as (team, index) for MatchConfirmation rows. The rating
    format is derived from the divisions, as ``record_match`` does, unless
    ``rating_format`` is passed. ``players`` reuses Players from an
    earlier match (``divisions`` is then ignored).
    """
    if players is None:
        if divisions is None:
            size = 2 if match_format == MatchFormat.DOUBLES else 1
            divisions = {team: MIXED[team][:size] for team in Team}
        players = {team: [_player(d) for d in divisions[team]] for team in Team}
    by_team: dict[Team, list[Player]] = {team: list(players[team]) for team in Team}
    if "rating_format" not in extra:
        extra["rating_format"] = derive_rating_format(
            match_format,
            [p.gender_division for p in by_team[Team.A]],
            [p.gender_division for p in by_team[Team.B]],
        )
    made: Match = MatchFactory.create(
        format=match_format,
        best_of=best_of,
        game_target=game_target,
        scoring_type=scoring_type,
        event=event,
        played_on=played_on,
        played_at=played_at,
        played_at_utc_offset=played_at_utc_offset,
        sequence=sequence,
        participants=False,
        games=False,
        **extra,
    )
    for team, members in by_team.items():
        for player in members:
            MatchParticipant.objects.create(match=made, player=player, team=team)
    for number, (a, b) in enumerate(games, start=1):
        Game.objects.create(
            match=made, game_number=number, team_a_score=a, team_b_score=b
        )
    for decision, chosen in (
        (ConfirmationDecision.CONFIRM, confirm),
        (ConfirmationDecision.DISPUTE, dispute),
    ):
        for team, index in chosen:
            MatchConfirmation.objects.create(
                match=made, player=by_team[team][index], decision=decision
            )
    if status != MatchStatus.PENDING:
        raw_update(made, status=status)
    return Match.objects.get(pk=made.pk), by_team


def varied_ledger() -> list[Match]:
    """Six matches in order of play: new players, first matches in a doubles
    category with and without an overall doubles rating, a singles rematch,
    and two self-reported ones."""
    event = EventFactory.create(
        kind=EventKind.TOURNAMENT, organizer=verified_organizer()
    )
    mixed, four = saved_match(event=event, divisions=MIXED, played_on=PLAYED_ON)
    man_a, woman_a = four[Team.A]
    woman_b, man_b = four[Team.B]
    open_doubles, _ = saved_match(
        event=event,
        players=four,
        rating_format=RatingFormat.DOUBLES,
        played_on=PLAYED_ON + timedelta(days=1),
        games=((3, 11), (11, 9), (2, 11)),
    )
    singles, two = saved_match(
        event=event,
        match_format=MatchFormat.SINGLES,
        divisions=MENS_SINGLES,
        played_on=PLAYED_ON + timedelta(days=2),
    )
    newcomer, other = two[Team.A][0], two[Team.B][0]
    # Two players with an overall doubles rating, two with none.
    mens, _ = saved_match(
        event=event,
        players={Team.A: [newcomer, other], Team.B: [man_a, man_b]},
        played_on=PLAYED_ON + timedelta(days=9),
    )
    assert mens.rating_format == RatingFormat.DOUBLES_MEN
    rematch, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [other], Team.B: [newcomer]},
        confirm=[(Team.A, 0), (Team.B, 0)],
        played_on=PLAYED_ON + timedelta(days=20),
    )
    again, _ = saved_match(
        players={Team.A: [woman_a, man_a], Team.B: [man_b, woman_b]},
        confirm=[(Team.A, 0), (Team.B, 0)],
        played_on=PLAYED_ON + timedelta(days=21),
        games=((11, 0), (11, 0)),
    )
    return [mixed, open_doubles, singles, mens, rematch, again]
