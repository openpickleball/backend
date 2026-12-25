"""Rules the partner match endpoints (#32) rely on. Made-up data only.

- ``can_submit_for_event``: the authority check that runs before a
  partner submission's codes are resolved.
- ``shared_with_partners``: which Players a partner response names.
- ``held_condition``: the SQL hold rule the reads expose.
"""

from datetime import date

import pytest
from django.contrib.auth.models import AnonymousUser
from django.db.models import BooleanField, ExpressionWrapper
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    FlagReason,
    FlagResolution,
    FlagRule,
    Match,
    MatchFlag,
    MatchStatus,
)
from apps.matches.permissions import can_submit_for_event
from apps.matches.tests.factories import MatchFactory, raw_update
from apps.matches.workflow import held_condition
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    PartnerApplicationFactory,
    approved_application,
)
from apps.players.models import Player
from apps.players.sharing import shared_with_partners
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


# can_submit_for_event


@pytest.fixture
def event() -> Event:
    made: Event = EventFactory.create(organizer=verified_organizer())
    return made


def _granted(event: Event) -> PartnerApplication:
    application = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=event.organizer, application=application
    )
    return application


def test_a_granted_application_may_submit_for_the_event(event: Event) -> None:
    assert can_submit_for_event(_granted(event), event) is True


def test_an_owned_application_may_submit_for_the_event(event: Event) -> None:
    application = approved_application(organizer=event.organizer)

    assert can_submit_for_event(application, event) is True


def test_an_application_with_no_grant_is_refused(event: Event) -> None:
    assert can_submit_for_event(approved_application(), event) is False


def test_an_unapproved_application_is_refused(event: Event) -> None:
    application: PartnerApplication = PartnerApplicationFactory.create()
    OrganizerApplicationGrantFactory.create(
        organizer=event.organizer, application=application
    )

    assert can_submit_for_event(application, event) is False


def test_a_suspended_application_is_refused(event: Event) -> None:
    application = _granted(event)
    application.suspended_at = timezone.now()
    application.save(update_fields=["suspended_at"])

    assert can_submit_for_event(application, event) is False


def test_an_unverified_organizers_event_is_refused() -> None:
    event: Event = EventFactory.create(organizer=OrganizerFactory.create())

    assert can_submit_for_event(_granted(event), event) is False


def test_an_organizer_unverified_after_the_grant_is_refused(event: Event) -> None:
    application = _granted(event)
    verifier = event.organizer.verified_by
    assert verifier is not None
    unverify_organizer(event.organizer, actor=verifier)

    assert can_submit_for_event(application, event) is False


def test_an_organizer_in_its_trial_still_gives_authority() -> None:
    event: Event = EventFactory.create(organizer=verified_organizer(trial=True))

    assert can_submit_for_event(_granted(event), event) is True


def test_a_member_with_mfa_may_submit_and_a_stranger_may_not(event: Event) -> None:
    member = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=member)

    assert can_submit_for_event(member, event) is True
    assert can_submit_for_event(UserFactory.create(), event) is False


def test_an_anonymous_actor_and_an_unsaved_event_are_refused(event: Event) -> None:
    application = _granted(event)
    unsaved = Event(organizer=event.organizer)

    assert can_submit_for_event(AnonymousUser(), event) is False
    assert can_submit_for_event(application, unsaved) is False


# shared_with_partners


def _player(**kwargs: object) -> Player:
    made: Player = PlayerFactory.create(**kwargs)
    return Player.objects.select_related("account").get(pk=made.pk)


def test_an_adult_with_an_active_account_is_shared() -> None:
    assert shared_with_partners(_player()) is True


def test_a_player_aged_13_to_17_is_shared_like_an_adult() -> None:
    assert shared_with_partners(_player(minor=True)) is True


def test_a_player_aged_13_to_17_whose_birth_data_was_removed_is_not_shared() -> None:
    player = _player(minor=True)
    player.birth_year = None
    player.birth_month = None
    player.save(update_fields=["birth_year", "birth_month"])

    assert shared_with_partners(_player_again(player)) is False


def test_a_player_aged_13_to_17_whose_account_is_inactive_is_not_shared() -> None:
    player = _player(minor=True)
    player.account.is_active = False
    player.account.save(update_fields=["is_active"])

    assert shared_with_partners(_player_again(player)) is False


def test_a_player_whose_account_is_inactive_is_not_shared() -> None:
    player = _player()
    player.account.is_active = False
    player.account.save(update_fields=["is_active"])

    assert shared_with_partners(_player_again(player)) is False


def _player_again(player: Player) -> Player:
    return Player.objects.select_related("account").get(pk=player.pk)


def test_a_player_whose_birth_data_was_removed_is_not_shared() -> None:
    player = _player()
    player.birth_year = None
    player.birth_month = None
    player.save(update_fields=["birth_year", "birth_month"])

    assert shared_with_partners(_player_again(player)) is False


def test_the_thirteenth_birthday_counts_from_the_end_of_the_month() -> None:
    player = _player()
    # Raw, as for a wrong birth year found later: a player under 13 is
    # never shared, even before the birth year and month are removed.
    Player.objects.filter(pk=player.pk).update(birth_year=2013, birth_month=2)
    loaded = _player_again(player)

    assert shared_with_partners(loaded, on=date(2026, 2, 27)) is False
    assert shared_with_partners(loaded, on=date(2026, 2, 28)) is True


# held_condition


def _match(status: MatchStatus = MatchStatus.CONFIRMED) -> Match:
    made: Match = MatchFactory.create(games=False, participants=False)
    raw_update(made, status=status)
    made.refresh_from_db()
    return made


def _held(match: Match) -> bool:
    value: bool = (
        Match.objects.annotate(
            is_held=ExpressionWrapper(held_condition(), output_field=BooleanField())
        )
        .values_list("is_held", flat=True)
        .get(pk=match.pk)
    )
    return value


def test_an_open_possible_duplicate_flag_holds_both_matches() -> None:
    earlier, later = _match(), _match(MatchStatus.PENDING)
    MatchFlag.objects.create(
        match=later, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=earlier
    )

    assert _held(earlier) is True
    assert _held(later) is True


def test_a_flag_to_a_voided_match_holds_nothing() -> None:
    earlier, later = _match(MatchStatus.VOIDED), _match()
    MatchFlag.objects.create(
        match=later, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=earlier
    )

    assert _held(later) is False


def test_a_resolved_flag_and_a_signal_flag_hold_nothing() -> None:
    earlier, later, signalled = _match(), _match(), _match()
    MatchFlag.objects.create(
        match=later,
        reason=FlagReason.POSSIBLE_DUPLICATE,
        duplicate_of=earlier,
        resolved_at=timezone.now(),
        resolution=FlagResolution.APPROVED,
    )
    MatchFlag.objects.create(
        match=signalled,
        reason=FlagReason.UNUSUAL_SUBMISSION,
        rule=FlagRule.FIRST_MATCHES,
    )

    assert _held(earlier) is False
    assert _held(later) is False
    assert _held(signalled) is False
