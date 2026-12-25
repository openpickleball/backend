"""Who may add, correct, and void an Event's matches as its Organizer (#566).

``organizer_change_refusal`` is the rule: a member (either role) of the
Event's verified Organizer, with MFA and no New Member Hold, and, for a
disputed match only, whose Player is not in the match's correction
chain or among the new players (#596); then the Organizer's trial and a
trial match; then the change window, until 30 days after the Event's end
date. Made-up data only.
"""

from datetime import date, timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import MemberRole, Organizer
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import (
    OrganizerMemberFactory,
    end_trial_for_test,
    verified_organizer,
    verify,
)
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, MatchStatus, MatchType
from apps.matches.permissions import (
    ORGANIZER_CHANGE_WINDOW_DAYS,
    OrganizerChangeRefusal,
    manages_event_matches,
    organizer_change_refusal,
)
from apps.matches.services import record_match
from apps.matches.tests.clock import pin_today
from apps.matches.tests.factories import (
    MatchFactory,
    direct_application,
    raw_update,
)
from apps.matches.workflow import edit_match
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

PLAYED_ON = date(2026, 6, 1)
END_DATE = date(2026, 6, 30)
WITHIN = END_DATE + timedelta(days=ORGANIZER_CHANGE_WINDOW_DAYS)
PAST = WITHIN + timedelta(days=1)


@pytest.fixture
def event() -> Event:
    made: Event = EventFactory.create(
        organizer=verified_organizer(),
        start_date=date(2026, 5, 1),
        end_date=END_DATE,
    )
    return made


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(2)]


def _member(
    event: Event, account: User | None = None, *, role: str = MemberRole.MATCH_MANAGER
) -> User:
    member: User = account or UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=member, role=role)
    return member


def _record(event: Event, players: list[Player]) -> Match:
    return record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:],
        games=((11, 7),),
        played_on=PLAYED_ON,
        submitted_by_user=_member(event),
        event=event,
    ).match


def test_the_window_lasts_thirty_days() -> None:
    assert ORGANIZER_CHANGE_WINDOW_DAYS == 30


@pytest.mark.parametrize("role", [MemberRole.ADMIN, MemberRole.MATCH_MANAGER])
def test_a_member_of_either_role_may_change_a_match(
    event: Event, players: list[Player], role: str
) -> None:
    match = _record(event, players)
    member = _member(event, role=role)

    assert organizer_change_refusal(member, match=match, today=WITHIN) is None
    assert manages_event_matches(member, match=match, today=WITHIN)


def test_a_member_may_add_a_match_to_the_event(
    event: Event, players: list[Player]
) -> None:
    member = _member(event)

    assert (
        organizer_change_refusal(
            member,
            event_id=event.pk,
            new_player_ids=[p.pk for p in players],
            today=WITHIN,
        )
        is None
    )


def test_past_the_window_is_refused(event: Event, players: list[Player]) -> None:
    match = _record(event, players)
    member = _member(event)

    assert (
        organizer_change_refusal(member, match=match, today=PAST)
        == OrganizerChangeRefusal.WINDOW_CLOSED
    )
    assert (
        organizer_change_refusal(member, event_id=event.pk, today=PAST)
        == OrganizerChangeRefusal.WINDOW_CLOSED
    )
    assert not manages_event_matches(member, match=match, today=PAST)


def test_the_window_defaults_to_today_in_utc(
    players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    today = pin_today(monkeypatch)
    open_event: Event = EventFactory.create(
        organizer=verified_organizer(),
        start_date=today - timedelta(days=60),
        end_date=today - timedelta(days=ORGANIZER_CHANGE_WINDOW_DAYS),
    )
    closed_event: Event = EventFactory.create(
        organizer=open_event.organizer,
        start_date=today - timedelta(days=60),
        end_date=today - timedelta(days=ORGANIZER_CHANGE_WINDOW_DAYS + 1),
    )
    member = _member(open_event)

    assert organizer_change_refusal(member, event_id=open_event.pk) is None
    assert (
        organizer_change_refusal(member, event_id=closed_event.pk)
        == OrganizerChangeRefusal.WINDOW_CLOSED
    )


def test_an_organizer_in_its_trial_is_refused(players: list[Player]) -> None:
    event: Event = EventFactory.create(
        organizer=verified_organizer(trial=True),
        start_date=date(2026, 5, 1),
        end_date=END_DATE,
    )
    member = _member(event)

    assert (
        organizer_change_refusal(member, event_id=event.pk, today=WITHIN)
        == OrganizerChangeRefusal.TRIAL
    )


def test_trial_comes_before_the_window(players: list[Player]) -> None:
    event: Event = EventFactory.create(
        organizer=verified_organizer(trial=True),
        start_date=date(2026, 5, 1),
        end_date=END_DATE,
    )
    member = _member(event)

    assert (
        organizer_change_refusal(member, event_id=event.pk, today=PAST)
        == OrganizerChangeRefusal.TRIAL
    )


def test_a_trial_match_is_refused_after_the_trial(players: list[Player]) -> None:
    organizer = verified_organizer(trial=True)
    event: Event = EventFactory.create(
        organizer=organizer, start_date=date(2026, 5, 1), end_date=END_DATE
    )
    match = _record(event, players)
    assert match.organizer_trial
    end_trial_for_test(organizer)
    member = _member(event)

    assert (
        organizer_change_refusal(member, match=match, today=WITHIN)
        == OrganizerChangeRefusal.TRIAL
    )


@pytest.mark.parametrize("status", [MatchStatus.PENDING, MatchStatus.CONFIRMED])
def test_a_member_whose_player_plays_may_change_a_pending_or_confirmed_match(
    event: Event, players: list[Player], status: str
) -> None:
    match = _record(event, players)
    raw_update(match, status=status)
    playing = _member(event, players[0].account)

    assert organizer_change_refusal(playing, match=match, today=WITHIN) is None
    assert manages_event_matches(playing, match=match, today=WITHIN)


def test_a_member_may_add_or_correct_with_their_own_player(
    event: Event, players: list[Player]
) -> None:
    match = _record(event, players)
    own = PlayerFactory.create()
    member = _member(event, own.account)

    assert (
        organizer_change_refusal(
            member, event_id=event.pk, new_player_ids=[own.pk], today=WITHIN
        )
        is None
    )
    assert (
        organizer_change_refusal(
            member, match=match, new_player_ids=[own.pk], today=WITHIN
        )
        is None
    )


def _correct_away(
    event: Event,
    match: Match,
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
) -> Match:
    """An organizer correction of ``match`` without ``players[0]``, so
    that player is only in its correction chain. Made inside the window."""
    pin_today(monkeypatch, WITHIN)
    return edit_match(
        match,
        actor=_member(event),
        reason="Made-up reason for a test.",
        format=MatchFormat.SINGLES,
        team_a=[PlayerFactory.create()],
        team_b=players[1:],
        games=((11, 5),),
        played_on=PLAYED_ON,
        as_organizer=True,
    )


def test_a_member_whose_player_plays_in_a_disputed_match_is_refused(
    event: Event, players: list[Player]
) -> None:
    match = _record(event, players)
    raw_update(match, status=MatchStatus.DISPUTED)
    playing = _member(event, players[0].account)

    assert (
        organizer_change_refusal(playing, match=match, today=WITHIN)
        == OrganizerChangeRefusal.DENIED
    )
    assert not manages_event_matches(playing, match=match, today=WITHIN)


def test_a_member_only_in_a_disputed_match_s_correction_chain_is_refused(
    event: Event, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    correction = _correct_away(event, _record(event, players), players, monkeypatch)
    raw_update(correction, status=MatchStatus.DISPUTED)
    chained = _member(event, players[0].account)

    assert (
        organizer_change_refusal(chained, match=correction, today=WITHIN)
        == OrganizerChangeRefusal.DENIED
    )


def test_a_member_only_in_a_confirmed_match_s_correction_chain_may_change_it(
    event: Event, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    correction = _correct_away(event, _record(event, players), players, monkeypatch)
    raw_update(correction, status=MatchStatus.CONFIRMED)
    chained = _member(event, players[0].account)

    assert organizer_change_refusal(chained, match=correction, today=WITHIN) is None


def test_a_disputed_correction_that_adds_the_member_is_refused(
    event: Event, players: list[Player]
) -> None:
    match = _record(event, players)
    raw_update(match, status=MatchStatus.DISPUTED)
    own = PlayerFactory.create()
    member = _member(event, own.account)

    assert organizer_change_refusal(member, match=match, today=WITHIN) is None
    assert (
        organizer_change_refusal(
            member, match=match, new_player_ids=[own.pk], today=WITHIN
        )
        == OrganizerChangeRefusal.DENIED
    )


def test_a_playing_member_past_the_window_gets_window_closed(
    event: Event, players: list[Player]
) -> None:
    match = _record(event, players)
    playing = _member(event, players[0].account)

    assert (
        organizer_change_refusal(playing, match=match, today=PAST)
        == OrganizerChangeRefusal.WINDOW_CLOSED
    )
    assert (
        organizer_change_refusal(
            playing,
            event_id=event.pk,
            new_player_ids=[players[0].pk],
            today=PAST,
        )
        == OrganizerChangeRefusal.WINDOW_CLOSED
    )


def test_a_playing_member_in_trial_gets_trial(players: list[Player]) -> None:
    organizer = verified_organizer(trial=True)
    event: Event = EventFactory.create(
        organizer=organizer, start_date=date(2026, 5, 1), end_date=END_DATE
    )
    match = _record(event, players)
    playing = _member(event, players[0].account)

    assert (
        organizer_change_refusal(playing, match=match, today=WITHIN)
        == OrganizerChangeRefusal.TRIAL
    )
    assert (
        organizer_change_refusal(
            playing,
            event_id=event.pk,
            new_player_ids=[players[0].pk],
            today=WITHIN,
        )
        == OrganizerChangeRefusal.TRIAL
    )


def test_a_disputed_match_with_a_playing_member_past_the_window_is_still_denied(
    event: Event, players: list[Player]
) -> None:
    match = _record(event, players)
    raw_update(match, status=MatchStatus.DISPUTED)
    playing = _member(event, players[0].account)

    assert (
        organizer_change_refusal(playing, match=match, today=PAST)
        == OrganizerChangeRefusal.DENIED
    )


def test_a_member_without_mfa_is_refused(event: Event, players: list[Player]) -> None:
    match = _record(event, players)
    member: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=member, mfa=False)

    assert (
        organizer_change_refusal(member, match=match, today=WITHIN)
        == OrganizerChangeRefusal.DENIED
    )


def test_a_held_new_member_is_refused(event: Event, players: list[Player]) -> None:
    match = _record(event, players)
    member: User = UserFactory.create()
    OrganizerMemberFactory.create(
        organizer=event.organizer,
        account=member,
        hold_ends_at=timezone.now() + timedelta(hours=5),
    )

    assert (
        organizer_change_refusal(member, match=match, today=WITHIN)
        == OrganizerChangeRefusal.DENIED
    )


def test_a_member_of_another_organizer_is_refused(
    event: Event, players: list[Player]
) -> None:
    match = _record(event, players)
    other: Event = EventFactory.create(organizer=verified_organizer())
    stranger = _member(other)

    assert (
        organizer_change_refusal(stranger, match=match, today=WITHIN)
        == OrganizerChangeRefusal.DENIED
    )
    assert (
        organizer_change_refusal(stranger, event_id=event.pk, today=WITHIN)
        == OrganizerChangeRefusal.DENIED
    )


def test_an_unverified_organizer_is_refused(
    event: Event, players: list[Player]
) -> None:
    match = _record(event, players)
    member = _member(event)
    verifier = event.organizer.verified_by
    assert verifier is not None
    unverify_organizer(event.organizer, actor=verifier)

    assert (
        organizer_change_refusal(member, match=match, today=WITHIN)
        == OrganizerChangeRefusal.DENIED
    )


def test_an_application_is_always_refused(event: Event, players: list[Player]) -> None:
    application = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=event.organizer, application=application
    )
    match = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:],
        games=((11, 7),),
        played_on=PLAYED_ON,
        submitted_by_application=application,
        event=event,
    ).match

    assert (
        organizer_change_refusal(application, match=match, today=WITHIN)
        == OrganizerChangeRefusal.DENIED
    )


def test_a_match_with_no_event_is_refused(players: list[Player]) -> None:
    match = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:],
        games=((11, 7),),
        played_on=PLAYED_ON,
        submitted_by_user=players[0].account,
    ).match
    other: Event = EventFactory.create(organizer=verified_organizer())

    assert (
        organizer_change_refusal(_member(other), match=match, today=WITHIN)
        == OrganizerChangeRefusal.DENIED
    )


@pytest.mark.parametrize("plays", [False, True])
@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.CONFIRMED, MatchStatus.DISPUTED]
)
def test_a_direct_match_is_refused_to_an_organizer_member(
    event: Event, players: list[Player], status: str, plays: bool
) -> None:
    # A direct match has no Event, so no Organizer (ADR 0128, #555): a
    # member may change their own matches (#596) only on their Events.
    match = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:],
        games=((11, 7),),
        played_on=PLAYED_ON,
        submitted_by_application=direct_application(),
        match_type=MatchType.TOURNAMENT,
    ).match
    raw_update(match, status=status)
    member = _member(event, players[0].account if plays else None)

    assert (
        organizer_change_refusal(member, match=match, today=WITHIN)
        == OrganizerChangeRefusal.DENIED
    )
    assert (
        organizer_change_refusal(member, event_id=event.pk, match=match, today=WITHIN)
        == OrganizerChangeRefusal.DENIED
    )


def test_no_event_and_no_match_is_refused(event: Event) -> None:
    assert organizer_change_refusal(_member(event)) == OrganizerChangeRefusal.DENIED


def test_an_unsaved_match_is_refused(event: Event) -> None:
    unsaved: Match = MatchFactory.build()

    assert (
        organizer_change_refusal(_member(event), match=unsaved, today=WITHIN)
        == OrganizerChangeRefusal.DENIED
    )


def test_an_inactive_account_is_refused(event: Event, players: list[Player]) -> None:
    match = _record(event, players)
    member = _member(event)
    User.objects.filter(pk=member.pk).update(is_active=False)

    assert (
        organizer_change_refusal(member, match=match, today=WITHIN)
        == OrganizerChangeRefusal.DENIED
    )


def test_a_stored_match_is_refused_when_its_organizer_re_enters_a_trial(
    event: Event, players: list[Player]
) -> None:
    match = _record(event, players)
    assert not match.organizer_trial
    member = _member(event)
    verifier = event.organizer.verified_by
    assert verifier is not None
    unverify_organizer(event.organizer, actor=verifier)
    verify(Organizer.objects.get(pk=event.organizer_id), trial=True)

    assert (
        organizer_change_refusal(member, match=match, today=WITHIN)
        == OrganizerChangeRefusal.TRIAL
    )
    assert not manages_event_matches(member, match=match, today=WITHIN)
