"""A player's own platform player ID link, through Log in with OPEN (#75).

``link_by_player_token`` makes a confirmed ``oauth_linked`` link for the
player a token was issued for. A player-proven link beats an Organizer's
(owner's decision on #75, point 3): an ``organizer_confirmed`` link of
the same application and platform player ID to another Player is marked
superseded, kept, recorded, and no longer resolves, and the OAuth link's
Player resolves for every Organizer. Made-up data only.
"""

import json
from typing import Any

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.exports.builder import build_export
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    PartnerApplicationFactory,
)
from apps.platform_links import services
from apps.platform_links.models import LinkSource, PlatformPlayerLink
from apps.platform_links.tests.conftest import PLATFORM_ID, Setup, member_of
from apps.players.models import Player
from apps.players.sharing import ratings_shared_with_partners
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

OTHER_ID = "made-up-platform-8842"


def _link(
    s: Setup, player: Player | None = None, platform_id: str = PLATFORM_ID
) -> Any:
    target = player or s.player
    return services.link_by_player_token(s.application, target.account, platform_id)


def _organizer_link(
    s: Setup, player: Player, *, confirm: bool = True, platform_id: str = PLATFORM_ID
) -> PlatformPlayerLink:
    link = services.create_link(
        s.member,
        s.organizer.pk,
        client_id=s.application.client_id,
        platform_player_id=platform_id,
        player_code=player.public_code,
    )
    if confirm:
        link = services.confirm_link(
            s.member,
            s.organizer.pk,
            client_id=s.application.client_id,
            player_code=player.public_code,
            platform_player_id=platform_id,
        )
    return link


def _second_organizer(s: Setup) -> Any:
    second = verified_organizer()
    OrganizerApplicationGrantFactory.create(organizer=second, application=s.application)
    return second, member_of(second)


def _events(action: AuditAction) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action).order_by("pk"))


def _no_platform_id(event: AuditEvent) -> None:
    text = json.dumps([event.before, event.after, event.reason])
    assert PLATFORM_ID not in text
    assert OTHER_ID not in text


def _resolve(s: Setup, organizer_id: int | None = None) -> Player | None:
    resolver = services.platform_player_resolver(s.application)
    return resolver(organizer_id or s.organizer.pk, PLATFORM_ID)


# --- the player's own link ---


def test_a_player_links_their_own_platform_id(setup: Setup) -> None:
    link, created = _link(setup)

    assert created
    stored = PlatformPlayerLink.objects.get()
    assert stored.pk == link.pk
    assert stored.source == LinkSource.OAUTH_LINKED
    assert stored.organizer_id is None
    assert stored.player == setup.player
    assert stored.platform_player_id == PLATFORM_ID
    assert stored.confirmed_by_id == setup.player.account_id
    assert stored.confirmed_at is not None
    assert stored.superseded_at is None
    (event,) = _events(AuditAction.PLATFORM_PLAYER_LINK_CREATE)
    assert event.actor_user_id == setup.player.account_id
    assert event.actor_application_id == setup.application.pk
    assert event.target_object_id == str(setup.player.pk)
    assert event.after == {
        "application": setup.application.client_id,
        "organizer": None,
        "source": "oauth_linked",
        "confirmed": True,
    }
    _no_platform_id(event)


def test_the_same_link_again_changes_nothing(setup: Setup) -> None:
    first, _ = _link(setup)

    again, created = _link(setup)

    assert not created
    assert again.pk == first.pk
    assert PlatformPlayerLink.objects.count() == 1
    assert len(_events(AuditAction.PLATFORM_PLAYER_LINK_CREATE)) == 1


def test_a_changed_id_for_the_same_player_is_refused(setup: Setup) -> None:
    _link(setup)

    with pytest.raises(services.PlatformLinkTaken) as raised:
        _link(setup, platform_id=OTHER_ID)

    assert PLATFORM_ID not in str(raised.value)
    assert OTHER_ID not in str(raised.value)
    assert list(
        PlatformPlayerLink.objects.values_list("platform_player_id", flat=True)
    ) == [PLATFORM_ID]
    assert len(_events(AuditAction.PLATFORM_PLAYER_LINK_CREATE)) == 1


def test_an_id_linked_to_another_player_is_refused(setup: Setup) -> None:
    other = PlayerFactory.create()
    _link(setup, other)

    with pytest.raises(services.PlatformLinkTaken):
        _link(setup)

    assert list(PlatformPlayerLink.objects.values_list("player_id", flat=True)) == [
        other.pk
    ]
    assert len(_events(AuditAction.PLATFORM_PLAYER_LINK_CREATE)) == 1


def test_another_application_keeps_its_own_links(setup: Setup) -> None:
    other = PartnerApplicationFactory.create()
    _link(setup)

    link, created = services.link_by_player_token(
        other, setup.player.account, PLATFORM_ID
    )

    assert created
    assert link.application_id == other.pk


def test_a_player_aged_13_to_17_links_like_an_adult(setup: Setup) -> None:
    minor = PlayerFactory.create(minor=True)

    link, created = _link(setup, minor)

    assert created
    assert link.player == minor
    assert services.shared_platform_player_ids(
        setup.application, setup.organizer.pk, [minor]
    ) == {minor.pk: PLATFORM_ID}


@pytest.mark.parametrize("minor", [False, True])
@pytest.mark.parametrize("case", ["removed_birth", "inactive"])
def test_a_player_not_shared_with_partners_cannot_link(
    setup: Setup, case: str, minor: bool
) -> None:
    player = PlayerFactory.create(minor=minor)
    if case == "removed_birth":
        Player.objects.filter(pk=player.pk).update(birth_year=None, birth_month=None)
    if case == "inactive":
        type(player.account).objects.filter(pk=player.account_id).update(
            is_active=False
        )
    player.account.refresh_from_db()

    with pytest.raises(services.PlayerNotLinkable):
        _link(setup, player)

    assert not PlatformPlayerLink.objects.exists()
    assert not AuditEvent.objects.filter(
        action=AuditAction.PLATFORM_PLAYER_LINK_CREATE
    ).exists()


def test_an_account_without_a_player_cannot_link(setup: Setup) -> None:
    with pytest.raises(services.PlayerNotLinkable):
        services.link_by_player_token(
            setup.application, UserFactory.create(), PLATFORM_ID
        )

    assert not PlatformPlayerLink.objects.exists()


def test_superseded_needs_an_organizer_link(setup: Setup) -> None:
    link, _ = _link(setup)

    with pytest.raises(IntegrityError), transaction.atomic():
        PlatformPlayerLink.objects.filter(pk=link.pk).update(
            superseded_at=timezone.now()
        )


# --- precedence (owner's decision on #75, point 3) ---


def test_an_organizer_link_to_the_same_player_stays_as_it_is(setup: Setup) -> None:
    organizer_link = _organizer_link(setup, setup.player)

    _link(setup)

    organizer_link.refresh_from_db()
    assert organizer_link.superseded_at is None
    assert not _events(AuditAction.PLATFORM_PLAYER_LINK_SUPERSEDE)
    assert _resolve(setup) == setup.player


def test_an_organizer_link_to_another_player_is_superseded_and_kept(
    setup: Setup,
) -> None:
    other = PlayerFactory.create()
    organizer_link = _organizer_link(setup, other)
    assert _resolve(setup) == other

    _link(setup)

    organizer_link.refresh_from_db()
    assert organizer_link.superseded_at is not None
    assert organizer_link.confirmed_at is not None
    assert organizer_link.player == other
    (event,) = _events(AuditAction.PLATFORM_PLAYER_LINK_SUPERSEDE)
    assert event.actor_user_id is None
    assert event.actor_application_id == setup.application.pk
    assert event.target_object_id == str(other.pk)
    assert event.after is not None
    assert event.after["organizer"] == setup.organizer.public_code
    assert event.after["superseded"] is True
    _no_platform_id(event)
    # The player's link resolves for the Organizer instead.
    assert _resolve(setup) == setup.player


def test_an_unconfirmed_organizer_link_is_superseded_too(setup: Setup) -> None:
    other = PlayerFactory.create()
    organizer_link = _organizer_link(setup, other, confirm=False)

    _link(setup)

    organizer_link.refresh_from_db()
    assert organizer_link.superseded_at is not None


def test_a_superseded_link_never_resolves_even_once_confirmed(setup: Setup) -> None:
    other = PlayerFactory.create()
    _organizer_link(setup, other, confirm=False)
    _link(setup)
    PlatformPlayerLink.objects.filter(source=LinkSource.OAUTH_LINKED).delete()

    services.confirm_link(
        setup.member,
        setup.organizer.pk,
        client_id=setup.application.client_id,
        player_code=other.public_code,
        platform_player_id=PLATFORM_ID,
    )

    assert _resolve(setup) is None


def test_only_the_same_platform_id_is_superseded(setup: Setup) -> None:
    other = PlayerFactory.create()
    kept = _organizer_link(setup, other, platform_id=OTHER_ID)

    _link(setup)

    kept.refresh_from_db()
    assert kept.superseded_at is None


def test_every_organizer_link_for_the_id_is_superseded(setup: Setup) -> None:
    other = PlayerFactory.create()
    first = _organizer_link(setup, other)
    second, second_member = _second_organizer(setup)
    third_player = PlayerFactory.create()
    services.create_link(
        second_member,
        second.pk,
        client_id=setup.application.client_id,
        platform_player_id=PLATFORM_ID,
        player_code=third_player.public_code,
    )

    _link(setup)

    assert (
        PlatformPlayerLink.objects.filter(
            source=LinkSource.ORGANIZER_CONFIRMED, superseded_at__isnull=False
        ).count()
        == 2
    )
    first.refresh_from_db()
    assert first.superseded_at is not None
    assert len(_events(AuditAction.PLATFORM_PLAYER_LINK_SUPERSEDE)) == 2


def test_the_player_link_resolves_for_every_organizer(setup: Setup) -> None:
    second, _ = _second_organizer(setup)

    _link(setup)

    assert _resolve(setup) == setup.player
    assert _resolve(setup, organizer_id=second.pk) == setup.player


def test_a_player_link_resolves_only_for_its_application(setup: Setup) -> None:
    _link(setup)
    other = PartnerApplicationFactory.create(organizer=setup.organizer)

    assert (
        services.platform_player_resolver(other)(setup.organizer.pk, PLATFORM_ID)
        is None
    )


def test_a_player_link_of_an_inactive_account_resolves_nothing(setup: Setup) -> None:
    _link(setup)
    type(setup.player.account).objects.filter(pk=setup.player.account_id).update(
        is_active=False
    )

    assert _resolve(setup) is None


def test_an_organizer_link_made_later_for_a_linked_id_is_superseded_at_once(
    setup: Setup,
) -> None:
    _link(setup)
    other = PlayerFactory.create()

    organizer_link = _organizer_link(setup, other)

    organizer_link.refresh_from_db()
    assert organizer_link.superseded_at is not None
    (event,) = _events(AuditAction.PLATFORM_PLAYER_LINK_SUPERSEDE)
    assert event.target_object_id == str(other.pk)
    assert event.actor_application_id == setup.application.pk
    _no_platform_id(event)
    assert _resolve(setup) == setup.player


def test_an_organizer_link_made_later_for_the_same_player_is_not_superseded(
    setup: Setup,
) -> None:
    _link(setup)

    organizer_link = _organizer_link(setup, setup.player)

    organizer_link.refresh_from_db()
    assert organizer_link.superseded_at is None
    assert not _events(AuditAction.PLATFORM_PLAYER_LINK_SUPERSEDE)


# --- the partner reads ---


def test_players_for_ids_follow_the_player_link(setup: Setup) -> None:
    other = PlayerFactory.create()
    _organizer_link(setup, other)
    second, _ = _second_organizer(setup)
    _link(setup)

    for organizer_id in (setup.organizer.pk, second.pk):
        found = services.players_for_platform_player_ids(
            setup.application, organizer_id, [PLATFORM_ID]
        )
        assert found == {PLATFORM_ID: setup.player}


def test_players_for_ids_with_a_player_link_is_one_query(
    setup: Setup, django_assert_num_queries: Any
) -> None:
    _link(setup)

    with django_assert_num_queries(1):
        found = services.players_for_platform_player_ids(
            setup.application, setup.organizer.pk, [PLATFORM_ID, OTHER_ID]
        )
        assert found[PLATFORM_ID].account.is_active
        assert ratings_shared_with_partners(found[PLATFORM_ID])


def test_shared_ids_show_the_player_link_for_every_organizer(setup: Setup) -> None:
    second, _ = _second_organizer(setup)
    _link(setup)

    shared = services.shared_platform_player_ids_by_organizer(
        setup.application,
        {setup.organizer.pk: [setup.player], second.pk: [setup.player]},
    )

    assert shared == {
        (setup.organizer.pk, setup.player.pk): PLATFORM_ID,
        (second.pk, setup.player.pk): PLATFORM_ID,
    }


def test_shared_ids_leave_out_a_superseded_link(setup: Setup) -> None:
    other = PlayerFactory.create()
    _organizer_link(setup, other)
    _link(setup)

    shared = services.shared_platform_player_ids(
        setup.application, setup.organizer.pk, [setup.player, other]
    )

    assert shared == {setup.player.pk: PLATFORM_ID}


def test_shared_ids_prefer_the_player_link_over_an_organizer_link(
    setup: Setup,
) -> None:
    _organizer_link(setup, setup.player, platform_id=OTHER_ID)
    _link(setup)

    shared = services.shared_platform_player_ids(
        setup.application, setup.organizer.pk, [setup.player]
    )

    assert shared == {setup.player.pk: PLATFORM_ID}


@pytest.mark.parametrize("case", ["removed_birth", "inactive"])
def test_shared_ids_leave_out_a_linked_player_no_longer_shared(
    setup: Setup, case: str
) -> None:
    _link(setup)
    if case == "removed_birth":
        Player.objects.filter(pk=setup.player.pk).update(
            birth_year=None, birth_month=None
        )
    else:
        type(setup.player.account).objects.filter(pk=setup.player.account_id).update(
            is_active=False
        )

    assert (
        services.shared_platform_player_ids(
            setup.application, setup.organizer.pk, [setup.player]
        )
        == {}
    )


def test_shared_ids_leave_out_a_player_link_of_a_removed_birth(setup: Setup) -> None:
    # The service refuses this player, so the link is written directly:
    # the read must leave the player out whatever wrote it.
    removed = PlayerFactory.create(minor=True)
    PlatformPlayerLink.objects.create(
        application=setup.application,
        platform_player_id=PLATFORM_ID,
        player=removed,
        source=LinkSource.OAUTH_LINKED,
        confirmed_by=removed.account,
        confirmed_at=timezone.now(),
    )
    Player.objects.filter(pk=removed.pk).update(birth_year=None, birth_month=None)

    assert (
        services.shared_platform_player_ids(
            setup.application, setup.organizer.pk, [removed]
        )
        == {}
    )


# --- the Organizer's list and the data export ---


def test_the_organizer_sees_a_superseded_link(setup: Setup) -> None:
    other = PlayerFactory.create()
    _organizer_link(setup, other)
    _link(setup)

    (view,) = services.list_links(setup.member, setup.organizer.pk)

    assert view.player == other.public_code
    assert view.superseded_at is not None


def test_the_export_lists_when_a_link_was_superseded(setup: Setup) -> None:
    _organizer_link(setup, setup.player, platform_id=OTHER_ID)
    other_account_player = PlayerFactory.create()
    services.link_by_player_token(
        setup.application, other_account_player.account, OTHER_ID
    )

    (row,) = build_export(setup.player.account).platform_player_links

    assert row.superseded_at is not None
    dumped = build_export(setup.player.account).model_dump(mode="json")
    assert "superseded_at" in dumped["platform_player_links"][0]


def test_the_linked_applications_of_a_player_follow_the_counting_rules(
    setup: Setup,
) -> None:
    def linked() -> set[int]:
        return set(services.applications_linked_to(setup.player.pk))

    assert linked() == set()
    _organizer_link(setup, setup.player, confirm=False)
    assert linked() == set()
    services.confirm_link(
        setup.member,
        setup.organizer.pk,
        client_id=setup.application.client_id,
        player_code=setup.player.public_code,
        platform_player_id=PLATFORM_ID,
    )
    assert linked() == {setup.application.pk}

    setup.organizer.application_grants.all().delete()
    assert linked() == set()

    _link(setup, platform_id=OTHER_ID)
    assert linked() == {setup.application.pk}
    setup.player.account.is_active = False
    setup.player.account.save(update_fields=["is_active"])
    assert linked() == set()
