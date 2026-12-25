"""Which endpoints may have an event (#85, ADR 0135).

The rules are a security boundary (hard rule 8): a rating event reaches
only an application linked to the player, and a match event only the
application that submitted the match and may still read it. Made-up data
only.
"""

from collections.abc import Callable

import pytest
from django.utils import timezone
from pytest_django import DjangoAssertNumQueries

from apps.clubs.services import unverify_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match
from apps.matches.tests.factories import MatchFactory
from apps.partners.approval import revoke_application
from apps.partners.models import OrganizerApplicationGrant, PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approved_application,
    reviewer,
)
from apps.platform_links import services as links
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.webhooks.models import WebhookEndpoint, WebhookEventType
from apps.webhooks.recipients import (
    event_still_allowed,
    match_recipients,
    rating_match_code,
    rating_recipients,
)
from apps.webhooks.tests.builders import endpoint_for, link_player, organizer_link
from apps.webhooks.tests.factories import WebhookEventFactory

pytestmark = pytest.mark.django_db

CONFIRMED = WebhookEventType.MATCH_CONFIRMED


@pytest.fixture
def player() -> Player:
    made: Player = PlayerFactory.create()
    return made


@pytest.fixture
def application() -> PartnerApplication:
    return approved_application()


def _set(application: PartnerApplication, **values: object) -> None:
    PartnerApplication.objects.filter(pk=application.pk).update(**values)


def _revoke(application: PartnerApplication) -> None:
    revoke_application(application, actor=reviewer(), reason="Made-up reason.")


REFUSED: list[Callable[[PartnerApplication], None]] = [
    lambda app: _set(app, suspended_at=timezone.now()),
    lambda app: _revoke(app),
    lambda app: _set(app, is_sandbox=True),
    lambda app: _set(app, scope_set=""),
]
REFUSED_IDS = ["suspended", "revoked", "sandbox", "no-scopes"]


# Rating events


def test_a_players_own_link_gets_their_rating(
    player: Player, application: PartnerApplication
) -> None:
    endpoint = endpoint_for(application)
    second = endpoint_for(application, WebhookEventType.RATING_UPDATED)
    link_player(application, player)

    assert rating_recipients(player.pk) == [endpoint, second]


def test_a_read_only_application_gets_a_linked_players_rating(player: Player) -> None:
    application = approved_application(ScopeSet.READ_ONLY)
    endpoint = endpoint_for(application)
    link_player(application, player)

    assert rating_recipients(player.pk) == [endpoint]


def test_an_application_with_no_link_gets_no_rating(
    player: Player, application: PartnerApplication
) -> None:
    endpoint_for(application)
    link_player(application, PlayerFactory.create())
    link_player(approved_application(), player)

    assert rating_recipients(player.pk) == []


def test_an_organizers_link_counts_once_confirmed(player: Player) -> None:
    parties = organizer_link(player)
    endpoint = endpoint_for(parties.application)

    parties.create()
    assert rating_recipients(player.pk) == []

    parties.confirm()
    assert rating_recipients(player.pk) == [endpoint]


def test_an_organizers_link_stops_counting_when_its_grant_is_removed(
    player: Player,
) -> None:
    parties = organizer_link(player)
    endpoint_for(parties.application)
    parties.create()
    parties.confirm()
    # Another Organizer still acts for the application: not this link's.
    other = organizer_link(PlayerFactory.create())
    OrganizerApplicationGrant.objects.filter(application=other.application).update(
        application=parties.application
    )

    OrganizerApplicationGrant.objects.filter(organizer=parties.organizer).delete()

    assert rating_recipients(player.pk) == []


def test_an_unverified_organizers_link_still_counts(player: Player) -> None:
    """As in the partner rating reads: acting for the application is the
    rule, and verification is not part of it."""
    parties = organizer_link(player)
    endpoint = endpoint_for(parties.application)
    parties.create()
    parties.confirm()

    verifier = parties.organizer.verified_by
    assert verifier is not None
    unverify_organizer(parties.organizer, actor=verifier, reason="Made-up reason.")
    parties.organizer.refresh_from_db()
    assert parties.organizer.verified_at is None

    assert rating_recipients(player.pk) == [endpoint]


def test_an_organizers_link_counts_for_the_application_it_owns(
    player: Player,
) -> None:
    parties = organizer_link(player)
    endpoint = endpoint_for(parties.application)
    parties.create()
    parties.confirm()
    OrganizerApplicationGrant.objects.all().delete()

    _set(parties.application, organizer=parties.organizer)

    assert rating_recipients(player.pk) == [endpoint]


def test_a_superseded_link_does_not_count(player: Player) -> None:
    parties = organizer_link(player)
    endpoint_for(parties.application)
    parties.create()
    parties.confirm()
    link = links.PlatformPlayerLink.objects.get(player=player)

    # The platform ID turns out to be another player's own.
    links.link_by_player_token(
        parties.application, PlayerFactory.create().account, link.platform_player_id
    )

    assert rating_recipients(player.pk) == []


def test_a_removed_app_gets_no_rating(
    player: Player, application: PartnerApplication
) -> None:
    endpoint_for(application)
    link_player(application, player)

    links.remove_player_link(application, player.account)

    assert rating_recipients(player.pk) == []


@pytest.mark.parametrize("refuse", REFUSED, ids=REFUSED_IDS)
def test_an_application_that_may_not_act_gets_no_rating(
    player: Player,
    application: PartnerApplication,
    refuse: Callable[[PartnerApplication], None],
) -> None:
    endpoint_for(application)
    link_player(application, player)

    refuse(application)

    assert rating_recipients(player.pk) == []


def test_an_unapproved_application_gets_no_rating(player: Player) -> None:
    application = PartnerApplicationFactory.create()
    endpoint_for(application)
    link_player(application, player)

    assert rating_recipients(player.pk) == []


def test_an_endpoint_that_is_off_or_did_not_ask_gets_no_rating(
    player: Player, application: PartnerApplication
) -> None:
    off = endpoint_for(application)
    WebhookEndpoint.objects.filter(pk=off.pk).update(disabled_at=timezone.now())
    endpoint_for(application, CONFIRMED)
    link_player(application, player)

    assert rating_recipients(player.pk) == []


def test_a_player_aged_13_to_17_is_shared_like_an_adult(
    application: PartnerApplication,
) -> None:
    minor = PlayerFactory.create(minor=True)
    endpoint = endpoint_for(application)
    link_player(application, minor)

    assert rating_recipients(minor.pk) == [endpoint]


def _deactivate(player: Player) -> None:
    player.account.is_active = False
    player.account.save(update_fields=["is_active"])


def _remove_birth(player: Player) -> None:
    Player.objects.filter(pk=player.pk).update(birth_year=None, birth_month=None)


def _make_under_13(player: Player) -> None:
    Player.objects.filter(pk=player.pk).update(birth_year=timezone.now().year - 5)


@pytest.mark.parametrize("change", [_deactivate, _remove_birth, _make_under_13])
def test_a_player_not_shared_with_partners_is_in_no_event(
    player: Player,
    application: PartnerApplication,
    change: Callable[[Player], None],
) -> None:
    endpoint_for(application)
    link_player(application, player)

    change(player)

    assert rating_recipients(player.pk) == []


def test_finding_no_endpoint_for_a_rating_is_one_query(
    player: Player, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    endpoint_for(approved_application())

    with django_assert_num_queries(1):
        assert rating_recipients(player.pk) == []


# The match a rating event may name


def _direct(application: PartnerApplication) -> Match:
    made: Match = MatchFactory.create(
        submitted_by_user=None, submitted_by_application=application
    )
    return made


def test_a_rating_names_the_match_only_to_the_app_that_may_read_it(
    application: PartnerApplication,
) -> None:
    match = _direct(application)

    assert rating_match_code(application, match) == match.public_code
    assert rating_match_code(approved_application(), match) is None
    assert rating_match_code(application, MatchFactory.create()) is None
    assert rating_match_code(application, None) is None


def test_a_rating_names_no_match_without_the_match_scope() -> None:
    application = approved_application(ScopeSet.READ_ONLY)

    assert rating_match_code(application, _direct(application)) is None


# Match events


def test_a_match_goes_to_the_application_that_submitted_it(
    application: PartnerApplication,
) -> None:
    endpoint = endpoint_for(application)
    endpoint_for(application, WebhookEventType.MATCH_DELETED)
    endpoint_for(approved_application())

    assert match_recipients(CONFIRMED, _direct(application)) == [endpoint]


def test_an_application_linked_to_a_participant_gets_no_match_event(
    application: PartnerApplication,
) -> None:
    match = _direct(approved_application())
    endpoint_for(application)
    for participant in match.participants.all():
        link_player(application, participant.player)

    assert match_recipients(CONFIRMED, match) == []


def test_a_players_own_match_asks_the_database_nothing(
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    match = MatchFactory.create()

    with django_assert_num_queries(0):
        assert match_recipients(CONFIRMED, match) == []


def test_a_removed_grant_ends_an_event_matchs_events() -> None:
    parties = organizer_link(PlayerFactory.create())
    endpoint = endpoint_for(parties.application)
    event = EventFactory.create(organizer=parties.organizer)
    match = MatchFactory.create(
        submitted_by_user=None,
        submitted_by_application=parties.application,
        event=event,
        played_on=event.start_date,
    )
    assert match_recipients(CONFIRMED, match) == [endpoint]

    OrganizerApplicationGrant.objects.all().delete()

    assert match_recipients(CONFIRMED, match) == []


@pytest.mark.parametrize("refuse", REFUSED, ids=REFUSED_IDS)
def test_an_application_that_may_not_act_gets_no_match_event(
    application: PartnerApplication,
    refuse: Callable[[PartnerApplication], None],
) -> None:
    endpoint_for(application)
    match = _direct(application)

    refuse(application)

    assert match_recipients(CONFIRMED, match) == []


def test_a_read_only_application_gets_no_match_event() -> None:
    application = approved_application(ScopeSet.READ_ONLY)
    endpoint_for(application)

    assert match_recipients(CONFIRMED, _direct(application)) == []


# The check before an event is sent


def test_a_waiting_event_is_checked_for_its_own_endpoint(
    player: Player, application: PartnerApplication
) -> None:
    endpoint = endpoint_for(application)
    other = endpoint_for(application)
    link_player(application, player)
    rating = WebhookEventFactory.create(
        endpoint=endpoint,
        event_type=WebhookEventType.RATING_UPDATED,
        player=player,
        match=None,
    )
    confirmed = WebhookEventFactory.create(
        endpoint=endpoint, match=_direct(application)
    )
    assert event_still_allowed(rating)
    assert event_still_allowed(confirmed)

    WebhookEndpoint.objects.filter(pk=endpoint.pk).update(disabled_at=timezone.now())

    assert other.is_active
    assert not event_still_allowed(rating)
    assert not event_still_allowed(confirmed)
