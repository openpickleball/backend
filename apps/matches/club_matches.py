"""Which matches a Club's page lists (#887, ADR 0176; #905, ADR 0177): one
rule, in ``club_matches()``.

A match belongs to one Club's list at most: the Club it names itself, or,
when it names none, the Club of its Event, and that only while the Club's
list of Events shows the Event (``apps.events.club_events``).

It is listed only while it counts (confirmed, and not on hold) and
EVERY player in it shows their Clubs (``shows_clubs_q()``) and is known to
be 18 or older today. One player who fails takes the whole match out, and
nothing says so.

The age is read as well as the setting. ``club_visibility`` is locked before
18, but the release before Club members can store it as shown for such a
player, during a deploy or after a rollback, and this list says where and
when somebody plays. The birth year and month are encrypted, so SQL cannot
compare them, and Python does. It collects the players known to be adults,
never the ones known to be minors: a player with no birth year or month is
not among them and takes the match out.

It takes no viewer, on purpose: everyone gets the same answer. It does not
look at a take down: find the Club first with
``apps.clubs.visibility.clubs_readable_by``.
"""

from collections.abc import Iterable

from django.db.models import Exists, OuterRef, Q, QuerySet

from apps.events.club_events import club_events
from apps.matches.models import Match, MatchParticipant
from apps.players.age import age_limit_date, is_adult
from apps.players.memberships import shows_clubs_q
from apps.players.models import Player


def _known_adults(player_ids: Iterable[int]) -> set[int]:
    """Which of these players are 18 or older today. One query."""
    players = Player.objects.filter(pk__in=player_ids).only("birth_year", "birth_month")
    today = age_limit_date()
    return {
        player.pk
        for player in players
        if player.birth_year is not None
        and player.birth_month is not None
        and is_adult(player.birth_year, player.birth_month, today)
    }


def club_matches(club_id: int) -> QuerySet[Match]:
    """The Club's matches that every signed-in Account may be shown, in no
    order.

    Those that name the Club (``Match.club``), whatever their Event, and
    those that name no Club and have an Event in ``club_events()``. Only an
    app's submission can name a Club, so a results file's matches and those
    an Organizer adds are here through their Event. A match that names
    another Club is never here, whatever its Event.

    Runs three queries of its own, and the result names the matches by
    primary key. ``counted()`` is the costly part at a large Club, so it runs
    once here and not again for the count and the page.
    """
    # Read first, as a list. As a subquery inside the OR below it raises
    # Postgres' cost estimate so far that it compiles the whole query first
    # (JIT): 2.0 s instead of 0.16 s at a Club with 5,000 matches.
    event_ids = list(club_events(club_id).values_list("pk", flat=True))
    # Look for a player who does not show their Clubs: a filter through
    # ``participants`` would match when only one of them does. A subquery of
    # Players, so one with no privacy row is simply not in it.
    hiding = MatchParticipant.objects.filter(match_id=OuterRef("pk")).exclude(
        player__in=Player.objects.filter(shows_clubs_q())
    )
    lineups = list(
        Match.objects.counted()
        .filter(
            Q(club_id=club_id) | Q(club_id__isnull=True, event_id__in=event_ids),
            ~Exists(hiding),
        )
        .values_list("pk", "participants__player_id")
    )
    adults = _known_adults({player_id for _, player_id in lineups})
    left_out = {match_id for match_id, player_id in lineups if player_id not in adults}
    return Match.objects.filter(pk__in={match_id for match_id, _ in lineups} - left_out)
