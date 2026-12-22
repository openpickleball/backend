"""Build made-up development records through the factories and services.

Every name and email comes from Faker through the factories under
``apps/*/tests/factories.py``, so nothing here is real player data
(CLAUDE.md, hard rule 1). Organizers are verified through
``verify_organizer()``, on basic evidence from an open Verification
Request that names a seeded Club with its grant (#372), and Matches go
through ``record_match()``, the same paths real data takes, so the rows
obey every rule the services enforce.
Two steps are test setup, not real paths: the factory ends each seeded
Organizer's trial (#371) at once, so the seeded Organizers are past
their trial and their matches are created confirmed; and each seeded
Player's Account gets the caller's dev password and a verified login
address at once (#195), so it can sign in without the email step.

This module imports factory_boy and Faker, which are development
dependencies. Only ``seed_dev_data`` imports it, after its DEBUG check.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from random import Random
from typing import TYPE_CHECKING

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.db.models import Max
from django.utils import timezone
from faker import Faker

from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Club, Organizer
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubRoleFactory,
    OrganizerFactory,
    OrganizerMemberFactory,
    verification_request,
    verify,
)
from apps.events.models import Event, EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    BestOf,
    GameTarget,
    MatchFormat,
    MatchStatus,
    ScoringType,
    Team,
)
from apps.matches.services import earliest_played_on, record_match
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.services import recompute_ratings

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

ORGANIZERS = 2
CLUBS = 2
MATCHES_PER_PLAYER = 2
PLAYERS_PER_TEAM = {MatchFormat.SINGLES: 1, MatchFormat.DOUBLES: 2}

# A lineup (both teams, in either order) and the date it was played.
type _LineupKey = tuple[frozenset[frozenset[int]], date]


@dataclass(frozen=True)
class DevLogin:
    """A seeded Player's login email and OPEN Code."""

    email: str
    player_code: str


@dataclass(frozen=True)
class SeedSummary:
    """How many of each record one run added, and the seeded Players'
    logins, in the order they were created."""

    players: int
    clubs: int
    organizers: int
    events: int
    matches: int
    logins: tuple[DevLogin, ...]


@dataclass(frozen=True)
class Source:
    """Where a match comes from: an Event, maybe at a Club, and who submits it."""

    submitter: "_User"
    first_day: date
    last_day: date
    event: Event | None = None
    club: Club | None = None


def reset_account_sequence() -> None:
    """Start the email prefix past every existing Account.

    Each Account takes a primary key above the one before, so starting at
    the largest key plus one never repeats a ``player{n}.`` prefix that an
    earlier run used.
    """
    largest = get_user_model().objects.aggregate(largest=Max("pk"))["largest"]
    # factory_boy carries no type hints.
    UserFactory.reset_sequence((largest or 0) + 1)  # type: ignore[no-untyped-call]


def _event_dates(rng: Random, today: date) -> tuple[date, date]:
    """An Event that started up to a year ago and ended within the last
    week, so its last weeks are inside the age limit on a match."""
    start = today - timedelta(days=rng.randint(30, 365))
    end = today - timedelta(days=rng.randint(0, 7))
    return start, end


def _first_match_day(start: date, today: date) -> date:
    """The first day an Event's seeded matches may be played: its start,
    or the oldest date ``record_match`` accepts (#594) plus a day, so a
    run that crosses midnight UTC still records every match."""
    return max(start, earliest_played_on(today) + timedelta(days=1))


def _game_winners(rng: Random, best_of: int) -> list[Team]:
    """Each game's winner, ending on the game that decides the match."""
    needed = best_of // 2 + 1
    winner = rng.choice([Team.A, Team.B])
    loser = Team.B if winner == Team.A else Team.A
    earlier = [winner] * (needed - 1) + [loser] * rng.randint(0, needed - 1)
    rng.shuffle(earlier)
    return [*earlier, winner]


def _games(rng: Random, best_of: int) -> list[tuple[int, int]]:
    """Scores to 11, each loser 2 or more behind."""
    games = []
    for winner in _game_winners(rng, best_of):
        loser_score = rng.randint(0, GameTarget.ELEVEN - 2)
        if winner == Team.A:
            games.append((int(GameTarget.ELEVEN), loser_score))
        else:
            games.append((loser_score, int(GameTarget.ELEVEN)))
    return games


def _draw(
    rng: Random,
    players: Sequence[Player],
    match_format: MatchFormat,
    first_day: date,
    last_day: date,
    used: set[_LineupKey],
) -> tuple[list[Player], list[Player], date]:
    """Two teams and a date whose lineup and date no earlier match used.

    A repeat would be an exact or near duplicate, which ``record_match``
    refuses or flags, so draw again until the pair is new.
    """
    size = PLAYERS_PER_TEAM[match_format]
    span = (last_day - first_day).days
    while True:
        picked = rng.sample(list(players), 2 * size)
        team_a, team_b = picked[:size], picked[size:]
        played_on = first_day + timedelta(days=rng.randint(0, span))
        key: _LineupKey = (
            frozenset(
                {
                    frozenset(player.pk for player in team_a),
                    frozenset(player.pk for player in team_b),
                }
            ),
            played_on,
        )
        if key not in used:
            used.add(key)
            return team_a, team_b, played_on


def verify_login_address(account: "_User") -> None:
    """Mark ``account``'s login address verified and primary, as a
    confirmed signup leaves it, so the Account can sign in at once."""
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )


def build_sources(
    *,
    event: Callable[[int], tuple[EventKind, date, date]],
    first_day: Callable[[date], date],
) -> list[Source]:
    """Make the Clubs, verified Organizers, and Events, and return where
    matches may come from: first each Organizer's Event, in order, then
    each Club at a granted Organizer's Event.

    ``event(index)`` gives Organizer ``index``'s Event kind and dates; it
    is called once per Organizer, after its member is made. ``first_day``
    gives the first day a match may be played at an Event from its start.
    """
    sources: list[Source] = []
    hosts: list[tuple[_User, Event]] = []
    # A match that names a Club needs an Event, and the Club's grant to the
    # Event's Organizer (ADR 0021). Each Club has an admin, who would make
    # the grant, and grants one of the seeded Organizers, which names it on
    # its Verification Request (#372).
    clubs: list[Club] = []
    for _ in range(CLUBS):
        club: Club = ClubFactory.create()
        ClubRoleFactory.create(club=club)
        clubs.append(club)
    for index in range(ORGANIZERS):
        organizer: Organizer = OrganizerFactory.create()
        # Every Organizer names, and is granted by, at least one Club: Club
        # i goes to Organizer i % ORGANIZERS (the Club matches below use
        # that grant), and an Organizer no Club reaches that way names
        # Club index % CLUBS.
        named = [c for i, c in enumerate(clubs) if i % ORGANIZERS == index]
        if not named:
            named = [clubs[index % len(clubs)]]
        verification_request(organizer, clubs=named)
        verify(organizer)
        member = OrganizerMemberFactory.create(organizer=organizer)
        kind, start, end = event(index)
        hosted: Event = EventFactory.create(
            organizer=organizer, kind=kind, start_date=start, end_date=end
        )
        hosts.append((member.account, hosted))
        sources.append(
            Source(
                submitter=member.account,
                event=hosted,
                first_day=first_day(start),
                last_day=end,
            )
        )
    for index, club in enumerate(clubs):
        submitter, host = hosts[index % len(hosts)]
        sources.append(
            Source(
                submitter=submitter,
                event=host,
                club=club,
                first_day=first_day(host.start_date),
                last_day=host.end_date,
            )
        )
    return sources


def seed(
    *,
    players: int,
    password: str,
    first_sequence: int | None = None,
    replay: bool = False,
) -> SeedSummary:
    """Add one set of made-up records and return what was added.

    Every seeded Player's Account gets ``password`` and a verified login
    address.

    With ``first_sequence``, the matches get sequence numbers from it up,
    one each, so the engine orders a day's matches the same way in every
    run (it breaks a tie by OPEN Code otherwise, which is random). Without
    it every match has sequence 0, as before.

    With ``replay``, one ``recompute_ratings()`` after the last match sets
    every rating from the whole ledger, so the ratings do not depend on
    the order a worker ran the live updates in. Without it the ratings
    come from those live updates only, as before.

    Each Match is recorded in its own ``record_match()`` call with no outer
    transaction, because its advisory locks last until the outermost
    transaction ends.
    """
    rng = Faker().random
    today = timezone.localdate()
    reset_account_sequence()

    kinds = list(EventKind)
    sources = build_sources(
        event=lambda index: (kinds[index % len(kinds)], *_event_dates(rng, today)),
        first_day=lambda start: _first_match_day(start, today),
    )

    pool: list[Player] = PlayerFactory.create_batch(players, account__password=password)
    for player in pool:
        verify_login_address(player.account)

    used: set[_LineupKey] = set()
    formats = [MatchFormat.SINGLES, MatchFormat.DOUBLES]
    matches = MATCHES_PER_PLAYER * players
    for index in range(matches):
        source = sources[index % len(sources)]
        # Advance the format once per pass over the sources, so each
        # source gets both formats (index % 4 would fix index % 2).
        match_format = formats[(index // len(sources)) % len(formats)]
        team_a, team_b, played_on = _draw(
            rng, pool, match_format, source.first_day, source.last_day, used
        )
        best_of = rng.choice(list(BestOf))
        recorded = record_match(
            format=match_format,
            team_a=team_a,
            team_b=team_b,
            games=_games(rng, best_of),
            played_on=played_on,
            best_of=best_of,
            game_target=GameTarget.ELEVEN,
            scoring_type=ScoringType.SIDE_OUT,
            submitted_by_user=source.submitter,
            event=source.event,
            club=source.club,
            sequence=0 if first_sequence is None else first_sequence + index,
        )
        if not recorded.created or recorded.match.status != MatchStatus.CONFIRMED:
            raise RuntimeError("A seeded match was not created confirmed.")
    if replay:
        recompute_ratings()

    return SeedSummary(
        players=players,
        clubs=CLUBS,
        organizers=ORGANIZERS,
        events=ORGANIZERS,
        matches=matches,
        logins=tuple(
            DevLogin(email=player.account.email, player_code=player.public_code)
            for player in pool
        ),
    )
