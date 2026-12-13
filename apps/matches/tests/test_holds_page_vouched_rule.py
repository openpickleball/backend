"""``vouched`` on a page of holds is the rule for one match (#621).

``matches_vouched_at_own_level`` reads a whole page in a fixed number of
queries. These tests compare it with the rule written out one match and
one flag at a time, on a page that mixes every kind of match. Made-up
data only.
"""

from datetime import date

import pytest
from django.db.models import Q
from django.test import Client
from django.utils import timezone
from pytest_django import DjangoAssertNumQueries

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import (
    ClubFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    FlagReason,
    FlagResolution,
    Match,
    MatchFlag,
    MatchParticipant,
    MatchStatus,
    MatchVouch,
    Team,
)
from apps.matches.tests.factories import DoublesMatchFactory, direct_application
from apps.matches.workflow import (
    matches_vouched_at_own_level,
    vouch_for_match,
    vouched_at_own_level,
)
from apps.partners.tests.factories import approved_application
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

PLAYED_ON = date(2026, 5, 1)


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


def _one_at_a_time(match: Match, account: User) -> bool:
    """The rule of #270 for one match, flag by flag."""
    held_by = [
        flag
        for flag in MatchFlag.objects.filter(
            Q(match=match) | Q(duplicate_of=match),
            reason=FlagReason.POSSIBLE_DUPLICATE,
            resolved_at=None,
        ).select_related("match", "duplicate_of")
        if flag.duplicate_of is not None
        and (flag.duplicate_of if flag.match == match else flag.match).status
        != MatchStatus.VOIDED
    ]
    own = MatchParticipant.objects.filter(match=match, player__account=account).first()
    for flag in held_by:
        vouches = MatchVouch.objects.filter(flag=flag, match=match)
        if match.event_id is None or match.organizer_trial:
            if own is None:
                return False
            vouches = vouches.filter(
                account__in=MatchParticipant.objects.filter(
                    match=match, team=own.team
                ).values("player__account")
            )
        if not vouches.exists():
            return False
    return bool(held_by)


def test_a_mixed_page_agrees_with_the_rule_for_one_match() -> None:
    p = [PlayerFactory.create() for _ in range(8)]
    organizer = verified_organizer()
    event = EventFactory.create(organizer=organizer)
    member: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    team_a, team_b = p[0].account, p[2].account
    expected: dict[int, bool] = {}  # For p[0], on team A of each match.

    # One flag with both its matches on the page, one of them vouched for.
    mine, other = _match(p[:4]), _match(p[:4])
    _flag(mine, other)
    vouch_for_match(mine, actor=team_a)
    expected |= {mine.pk: True, other.pk: False}
    # Only the other team vouched.
    theirs = _match(p[:4])
    _flag(theirs, _match(p[:4]))
    vouch_for_match(theirs, actor=team_b)
    expected[theirs.pk] = False
    # A teammate vouched on one flag, and a second flag opened later.
    later_flag = _match(p[:4])
    _flag(_match(p[:4]), later_flag)
    vouch_for_match(later_flag, actor=p[1].account)
    _flag(later_flag, _match(p[:4]))
    expected[later_flag.pk] = False
    # Both flags vouched for, one by each side of the link.
    both_flags = _match(p[:4])
    _flag(_match(p[:4]), both_flags)
    _flag(both_flags, _match(p[:4]))
    vouch_for_match(both_flags, actor=team_a)
    expected[both_flags.pk] = True
    # A flag whose other match is voided, and a resolved one, need no vouch.
    ended = _match(p[:4])
    _flag(ended, _match(p[:4]))
    vouch_for_match(ended, actor=team_a)
    _flag(ended, _match(p[:4], status=MatchStatus.VOIDED))
    _flag(_match(p[:4], status=MatchStatus.VOIDED), ended)
    _flag(ended, _match(p[:4]), resolved=True)
    expected[ended.pk] = True
    # No open flag holds it.
    free = _match(p[:4])
    expected[free.pk] = False
    # p[1] is on the other team here, so that vouch is not p[0]'s team's.
    swapped = _match([p[0], p[2], p[1], p[3]])
    _flag(swapped, _match([p[0], p[2], p[1], p[3]]))
    vouch_for_match(swapped, actor=p[1].account)
    expected[swapped.pk] = False
    # Trial matches: the players' level, though they have an Event. An
    # application's vouch, which no service writes there, is no team's.
    trial_mine = _match(p[:4], event=event, organizer_trial=True)
    trial_theirs = _match(p[:4], event=event, organizer_trial=True)
    trial_flag = _flag(trial_mine, trial_theirs)
    vouch_for_match(trial_mine, actor=team_a)
    vouch_for_match(trial_theirs, actor=team_b)
    MatchVouch.objects.create(
        flag=trial_flag, match=trial_theirs, application=approved_application()
    )
    expected |= {trial_mine.pk: True, trial_theirs.pk: False}
    # A direct match with a Club.
    direct = _match(
        p[:4],
        direct=True,
        submitted_by_application=direct_application(),
        club=ClubFactory.create(),
    )
    _flag(direct, _match(p[:4]))
    vouch_for_match(direct, actor=team_a)
    expected[direct.pk] = True
    # Event matches: any vouch counts, for members and players alike.
    event_mine, event_other = _match(p[4:], event=event), _match(p[4:], event=event)
    _flag(event_mine, event_other)
    vouch_for_match(event_mine, actor=member)

    page = list(Match.objects.order_by("pk"))
    for account in [player.account for player in p] + [member]:
        vouched = matches_vouched_at_own_level(page, account)
        assert vouched == {m.pk for m in page if _one_at_a_time(m, account)}
        assert vouched == {m.pk for m in page if vouched_at_own_level(m, account)}
    mine_vouched = matches_vouched_at_own_level(page, team_a)
    assert {pk: pk in mine_vouched for pk in expected} == expected
    assert matches_vouched_at_own_level(page, member) == {event_mine.pk}

    # The list gives the same answers.
    client = Client()
    client.force_login(team_a)
    items = client.get("/api/v1/me/matches/holds", {"limit": 100}).json()["items"]
    listed = {item["match"]["code"]: item["vouched"] for item in items}
    assert listed == {
        m.public_code: m.pk in mine_vouched for m in page if m.public_code in listed
    }
    assert {mine.public_code, other.public_code, direct.public_code} <= set(listed)


def test_an_empty_page_runs_no_query(
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    account: User = UserFactory.create()
    with django_assert_num_queries(0):
        assert matches_vouched_at_own_level([], account) == set()
