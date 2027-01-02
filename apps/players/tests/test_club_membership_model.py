"""``players.ClubMembership`` (#884, ADR 0173). Made-up data only."""

import pytest
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import ClubFactory
from apps.players.models import (
    ClubMembership,
    GenderDivision,
    Player,
    PlayerPrivacy,
    Visibility,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


def test_a_player_is_a_member_of_a_club_once() -> None:
    player, club = PlayerFactory.create(), ClubFactory.create()
    ClubMembership.objects.create(player=player, club=club)

    with pytest.raises(IntegrityError), transaction.atomic():
        ClubMembership.objects.create(player=player, club=club)


def test_deleting_the_club_or_the_player_deletes_the_membership() -> None:
    of_club = ClubMembership.objects.create(
        player=PlayerFactory.create(), club=ClubFactory.create()
    )
    of_player = ClubMembership.objects.create(
        player=PlayerFactory.create(), club=ClubFactory.create()
    )

    of_club.club.delete()
    of_player.player.delete()

    assert not ClubMembership.objects.exists()


def test_it_names_nobody() -> None:
    player, club = PlayerFactory.create(), ClubFactory.create()
    membership = ClubMembership.objects.create(player=player, club=club)

    text = str(membership)

    assert text == f"Club membership {membership.pk}"
    assert not admin.site.is_registered(ClubMembership)


def test_a_bad_link_gets_fixed_text() -> None:
    membership = ClubMembership()
    membership.player_id = "zqxj"
    membership.club_id = "zqxj"

    with pytest.raises(ValidationError) as caught:
        membership.clean_fields()

    assert "zqxj" not in str(caught.value)


def test_the_setting_is_private_unless_create_player_sets_it() -> None:
    raw = Player.objects.create(
        account=UserFactory.create(),
        display_name="Raw M.",
        birth_year=1990,
        birth_month=1,
        gender_division=GenderDivision.MENS,
    )

    assert PlayerPrivacy.objects.create(player=raw).club_visibility == "private"
    adult = PlayerFactory.create()
    minor = PlayerFactory.create(minor=True)
    assert adult.privacy.club_visibility == Visibility.SIGNED_IN
    assert minor.privacy.club_visibility == Visibility.PRIVATE
