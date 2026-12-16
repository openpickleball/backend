"""The signed-in player's matches by state (#338) and format (#639). Made-up data only.

``workflow.my_matches`` lists the matches a Player played in, filtered by
any of the ``MyMatchState`` values. A match may meet the conditions of
several states, but each value lists only the matches whose one
``viewer_state`` it is (#445). The held half of ``needs-you`` is decided
in SQL, so it must agree with ``vouched_at_own_level``.
"""

from collections.abc import Collection
from datetime import date

import pytest
from django.utils import timezone

from apps.clubs.tests.factories import ClubFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    FlagReason,
    FlagResolution,
    FlagRule,
    Match,
    MatchFlag,
    MatchFormat,
    MatchParticipant,
    MatchStatus,
    RatingFormat,
    Team,
)
from apps.matches.tests.factories import (
    DoublesMatchFactory,
    MatchFactory,
    confirm_both_teams,
)
from apps.matches.workflow import (
    MyMatchState,
    _state_filter,
    awaiting_confirmation,
    confirm_match,
    my_matches,
    viewer_state,
    vouch_for_match,
    vouchable_holds,
    vouched_at_own_level,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

PLAYED_ON = date(2026, 5, 1)


def _players(count: int = 4) -> list[Player]:
    return [PlayerFactory.create() for _ in range(count)]


def _match(
    players: list[Player], status: str = MatchStatus.CONFIRMED, **kwargs: object
) -> Match:
    """A doubles match: the first two players against the last two."""
    match: Match = DoublesMatchFactory.create(
        participants=False, played_on=PLAYED_ON, status=status, **kwargs
    )
    for index, player in enumerate(players):
        MatchParticipant.objects.create(
            match=match, player=player, team=Team.A if index < 2 else Team.B
        )
    if status == MatchStatus.CONFIRMED:
        confirm_both_teams(match)
    return match


def _flag(match: Match, duplicate_of: Match, *, resolved: bool = False) -> MatchFlag:
    flag = MatchFlag(
        match=match, duplicate_of=duplicate_of, reason=FlagReason.POSSIBLE_DUPLICATE
    )
    if resolved:
        flag.resolution = FlagResolution.APPROVED
        flag.resolved_at = timezone.now()
    flag.save()
    return flag


def _pks(player: Player, *states: MyMatchState) -> set[int]:
    return set(my_matches(player, states).values_list("pk", flat=True))


def _only(player: Player, match: Match) -> set[MyMatchState]:
    """The states ``match`` is listed under for ``player``."""
    return {state for state in MyMatchState if match.pk in _pks(player, state)}


def test_the_values_are_the_six_states() -> None:
    assert [state.value for state in MyMatchState] == [
        "needs-you",
        "waiting",
        "disputed",
        "on-hold",
        "confirmed",
        "voided",
    ]


def test_no_state_lists_every_own_match_of_any_status() -> None:
    players = _players()
    mine = {
        _match(players, status=status).pk
        for status in (
            MatchStatus.PENDING,
            MatchStatus.CONFIRMED,
            MatchStatus.DISPUTED,
            MatchStatus.VOIDED,
        )
    }
    _match(_players())

    for player in players:
        assert _pks(player) == mine


def test_a_pending_match_nobody_on_your_team_confirmed_needs_you() -> None:
    players = _players()
    pending = _match(players, status=MatchStatus.PENDING)

    for player in players:
        assert _only(player, pending) == {MyMatchState.NEEDS_YOU}


def test_once_your_team_confirms_the_match_is_waiting_for_the_other_team() -> None:
    players = _players()
    pending = _match(players, status=MatchStatus.PENDING)
    confirm_match(pending, actor=players[0].account)

    assert _only(players[0], pending) == {MyMatchState.WAITING}
    assert _only(players[1], pending) == {MyMatchState.WAITING}
    assert _only(players[2], pending) == {MyMatchState.NEEDS_YOU}
    assert _only(players[3], pending) == {MyMatchState.NEEDS_YOU}


def test_disputed_confirmed_and_voided_follow_the_status() -> None:
    players = _players()
    disputed = _match(players, status=MatchStatus.DISPUTED)
    confirmed = _match(players, status=MatchStatus.CONFIRMED)
    voided = _match(players, status=MatchStatus.VOIDED)

    assert _only(players[0], disputed) == {MyMatchState.DISPUTED}
    assert _only(players[0], confirmed) == {MyMatchState.CONFIRMED}
    assert _only(players[0], voided) == {MyMatchState.VOIDED}


def test_a_held_self_reported_match_needs_you_until_your_team_vouches() -> None:
    players = _players()
    held = _match(players)
    other = _match(players)
    _flag(other, held)

    # It meets the conditions of needs-you, on-hold, and confirmed, and
    # is listed under needs-you only.
    assert _only(players[0], held) == {MyMatchState.NEEDS_YOU}
    assert _only(players[2], held) == {MyMatchState.NEEDS_YOU}

    vouch_for_match(held, actor=players[1].account)

    assert _only(players[0], held) == {MyMatchState.ON_HOLD}
    assert _only(players[2], held) == {MyMatchState.NEEDS_YOU}


def test_a_resolved_flag_holds_nothing() -> None:
    players = _players()
    match = _match(players)
    _flag(_match(players), match, resolved=True)

    assert _only(players[0], match) == {MyMatchState.CONFIRMED}


def test_a_flag_whose_other_match_is_voided_holds_nothing() -> None:
    players = _players()
    match = _match(players)
    _flag(_match(players, status=MatchStatus.VOIDED), match)

    assert _only(players[0], match) == {MyMatchState.CONFIRMED}


def test_a_voided_match_is_never_on_hold() -> None:
    players = _players()
    voided = _match(players, status=MatchStatus.VOIDED)
    _flag(voided, _match(players))

    assert _only(players[0], voided) == {MyMatchState.VOIDED}


def test_a_signal_only_flag_holds_nothing() -> None:
    players = _players()
    match = _match(players)
    MatchFlag.objects.create(
        match=match, reason=FlagReason.UNUSUAL_SUBMISSION, rule=FlagRule.FIRST_MATCHES
    )

    assert _only(players[0], match) == {MyMatchState.CONFIRMED}


def test_a_held_event_match_is_on_hold_but_never_needs_you() -> None:
    players = _players()
    event = EventFactory.create(organizer=verified_organizer())
    held = _match(players, event=event)
    _flag(_match(players, event=event), held)

    assert _only(players[0], held) == {MyMatchState.ON_HOLD}


def test_a_held_trial_match_needs_you() -> None:
    players = _players()
    event = EventFactory.create(organizer=verified_organizer())
    held = _match(players, event=event, organizer_trial=True)
    _flag(_match(players, event=event, organizer_trial=True), held)

    assert MyMatchState.NEEDS_YOU in _only(players[0], held)


def test_a_held_legacy_club_match_never_needs_you() -> None:
    players = _players()
    club = ClubFactory.create()
    held = _match(players, club=club)
    _flag(_match(players), held)

    assert _only(players[0], held) == {MyMatchState.ON_HOLD}


def test_states_combine_as_any_of_and_list_each_match_once() -> None:
    players = _players()
    pending = _match(players, status=MatchStatus.PENDING)
    disputed = _match(players, status=MatchStatus.DISPUTED)
    held = _match(players)
    _flag(_match(players, status=MatchStatus.PENDING), held)
    _match(players, status=MatchStatus.VOIDED)

    states: Collection[MyMatchState] = (
        MyMatchState.NEEDS_YOU,
        MyMatchState.DISPUTED,
        MyMatchState.ON_HOLD,
        MyMatchState.CONFIRMED,
    )
    listed = my_matches(players[0], states)
    # held meets needs-you, on-hold, and confirmed: it is counted once.
    assert listed.count() == len(listed) == 4
    assert {pending.pk, disputed.pk, held.pk} <= {m.pk for m in listed}


def test_a_match_format_keeps_only_that_format() -> None:
    """#639: every doubles category is doubles, and the format combines
    with the states as "and"."""
    players = _players()
    singles = MatchFactory.create(
        participants=False, played_on=PLAYED_ON, status=MatchStatus.CONFIRMED
    )
    MatchParticipant.objects.create(match=singles, player=players[0], team=Team.A)
    MatchParticipant.objects.create(match=singles, player=players[2], team=Team.B)
    doubles = {
        _match(players, rating_format=rating_format).pk
        for rating_format in (
            RatingFormat.DOUBLES,
            RatingFormat.MIXED_DOUBLES,
            RatingFormat.DOUBLES_MEN,
            RatingFormat.DOUBLES_WOMEN,
        )
    }
    voided = _match(players, status=MatchStatus.VOIDED)

    def pks(match_format: MatchFormat | None, *states: MyMatchState) -> list[int]:
        matches = my_matches(players[0], states, match_format=match_format)
        return sorted(matches.values_list("pk", flat=True))

    assert pks(MatchFormat.SINGLES) == [singles.pk]
    assert pks(MatchFormat.DOUBLES) == sorted({*doubles, voided.pk})
    assert pks(MatchFormat.DOUBLES, MyMatchState.CONFIRMED) == sorted(doubles)
    assert pks(MatchFormat.SINGLES, MyMatchState.VOIDED) == []
    assert pks(None) == sorted({singles.pk, *doubles, voided.pk})


def test_another_players_matches_never_appear() -> None:
    players = _players()
    others = _players()
    _match(others, status=MatchStatus.PENDING)
    held = _match(others)
    _flag(_match(others), held)

    for state in MyMatchState:
        assert _pks(players[0], state) == set()
    assert _pks(players[0]) == set()


def test_the_held_half_agrees_with_vouched_at_own_level() -> None:
    p = _players(16)
    event = EventFactory.create(organizer=verified_organizer())

    # Unvouched.
    _flag(_match(p[0:4]), _match(p[0:4]))
    # One team vouched.
    one_team = _match(p[4:8])
    _flag(_match(p[4:8]), one_team)
    vouch_for_match(one_team, actor=p[6].account)
    # The other side voided: nothing holds either match.
    _flag(_match(p[0:4], status=MatchStatus.VOIDED), _match(p[0:4]))
    # Two flags, the first vouched by team A, the second opened later.
    twice = _match(p[8:12])
    _flag(_match(p[8:12]), twice)
    vouch_for_match(twice, actor=p[8].account)
    _flag(twice, _match(p[8:12]))
    # A trial match, vouched by team B.
    trial = _match(p[12:16], event=event, organizer_trial=True)
    _flag(_match(p[12:16], event=event, organizer_trial=True), trial)
    vouch_for_match(trial, actor=p[15].account)
    # Teams that change between matches: p1 is on p0's team in one match
    # and on the other team in the held one, and p2 the reverse. p1's
    # vouch covers only p1's team of the held match.
    _match([p[0], p[1], p[2], p[3]], status=MatchStatus.DISPUTED)
    swapped = _match([p[0], p[2], p[1], p[3]])
    _flag(_match([p[0], p[2], p[1], p[3]]), swapped)
    vouch_for_match(swapped, actor=p[1].account)
    # An Event match: not at the player level.
    _flag(_match(p[12:16], event=event), _match(p[12:16], event=event))
    # A pending held match, so awaiting_confirmation also lists it.
    _flag(_match(p[0:4], status=MatchStatus.PENDING), _match(p[4:8]))

    checked = 0
    for player in p:
        # The needs-you condition itself, before the viewer_state order.
        needs_you = set(
            Match.objects.filter(participants__player=player)
            .filter(_state_filter(player, MyMatchState.NEEDS_YOU))
            .values_list("pk", flat=True)
        )
        awaiting = set(awaiting_confirmation(player).values_list("pk", flat=True))
        vouchable = set(vouchable_holds(player.account).values_list("pk", flat=True))
        played = set(
            Match.objects.filter(participants__player=player).values_list(
                "pk", flat=True
            )
        )
        for match in Match.objects.filter(pk__in=played):
            if match.pk in vouchable:
                expected = match.pk in awaiting or not vouched_at_own_level(
                    match, player.account
                )
                checked += 1
            else:
                expected = match.pk in awaiting
            assert (match.pk in needs_you) == expected, (player.pk, match.pk)
    assert checked


def test_each_value_lists_exactly_the_matches_with_that_viewer_state() -> None:
    """#445: ``show`` filters on each match's one ``viewer_state``, so a
    filter and the match tags always agree, and every value together lists
    each match once."""
    p = _players(8)
    event = EventFactory.create(organizer=verified_organizer())
    trial = {"event": event, "organizer_trial": True}
    for status in MatchStatus.values:
        for kwargs in ({}, {"event": event}, trial):
            if status == MatchStatus.DISPUTED and kwargs:
                continue
            _match(p[0:4], status, **kwargs)
            held = _match(p[0:4], status, **kwargs)
            _flag(_match(p[0:4], MatchStatus.CONFIRMED, **kwargs), held)
    # Team A confirms every other pending match, held ones included, and
    # vouches for every other held match it may vouch for, so states
    # overlap in every combination.
    pending = Match.objects.filter(status=MatchStatus.PENDING).order_by("pk")
    for match in list(pending)[::2]:
        confirm_match(match, actor=p[0].account)
    for match in vouchable_holds(p[0].account).order_by("pk")[::2]:
        vouch_for_match(match, actor=p[1].account)
    swapped = _match([p[0], p[4], p[2], p[5]], MatchStatus.PENDING)
    confirm_match(swapped, actor=p[2].account)

    for player in p[0:6]:
        played = Match.objects.filter(participants__player=player)
        tags = dict(played.annotate(tag=viewer_state(player)).values_list("pk", "tag"))
        assert tags
        assert None not in tags.values()
        for state in MyMatchState:
            expected = {pk for pk, tag in tags.items() if tag == state.value}
            assert _pks(player, state) == expected, (player.pk, state)
        everything = list(
            my_matches(player, list(MyMatchState)).values_list("pk", flat=True)
        )
        assert sorted(everything) == sorted(tags)
    assert {
        tag
        for player in p[0:4]
        for tag in Match.objects.filter(participants__player=player)
        .annotate(tag=viewer_state(player))
        .values_list("tag", flat=True)
    } == {state.value for state in MyMatchState}
