"""A player's row id can equal the birth year the admin tests look for (#953).

``test_the_list_shows_no_values`` failed on a page that showed no birth year:
the player's row id was 1937, and so was the made-up year. These tests give
the player that row id, and check that a year the page does show is still
found. Made-up data only.
"""

import pytest
from django.contrib.auth.models import Permission
from django.db import connection
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.players.models import Player
from apps.players.tests.admin_pages import without_row_ids
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

YEAR = 1937
LIST = "admin:players_player_changelist"
CHANGE = "admin:players_player_change"
REVEAL = "admin:players_player_personal_data"


@pytest.fixture
def staff_client(client: Client) -> Client:
    account = UserFactory.create(is_staff=True, email="staff@example.org")
    account.user_permissions.add(
        *Permission.objects.filter(
            content_type__app_label="players",
            codename__in=("view_player", "view_personal_data"),
        )
    )
    client.force_login(account)
    return client


def _player(display_name: str) -> Player:
    """A Player whose row id is the year."""
    # Unlike setval(), RESTART is undone when the test's transaction ends.
    with connection.cursor() as cursor:
        cursor.execute(
            f"ALTER TABLE {Player._meta.db_table} ALTER COLUMN id RESTART WITH {YEAR}"
        )
    player: Player = PlayerFactory.create(
        account__email="thessaly@example.org",
        birth_year=YEAR,
        display_name=display_name,
    )
    assert player.pk == YEAR
    return player


def _url(name: str) -> str:
    return reverse(name, args=[] if name == LIST else [YEAR])


@pytest.mark.parametrize("name", [LIST, CHANGE])
def test_a_row_id_is_not_taken_for_the_year(staff_client: Client, name: str) -> None:
    _player("Thessaly M.")

    page = staff_client.get(_url(name)).content.decode()

    assert f"/player/{YEAR}/" in page
    assert str(YEAR) not in without_row_ids(page)


@pytest.mark.parametrize("name", [LIST, CHANGE])
def test_a_year_the_page_shows_is_still_found(staff_client: Client, name: str) -> None:
    # The display name is on both pages, so it stands in for a leak.
    _player(f"Thessaly {YEAR}")

    page = staff_client.get(_url(name)).content.decode()

    assert str(YEAR) in without_row_ids(page)


def test_a_revealed_year_is_still_found(staff_client: Client) -> None:
    _player("Thessaly M.")

    page = staff_client.post(_url(REVEAL)).content.decode()

    assert str(YEAR) in without_row_ids(page)


@pytest.mark.parametrize(
    "shown",
    [
        "<td>{year}</td>",
        '<input name="birth_year" value="{year}">',
        '<a href="{admin}players/player/?birth_year={year}">Filter</a>',
        '<a href="{admin}players/player/5/change/?year={year}">Player</a>',
        '<a href="{admin}players/player/{year}/change/">Born {year}</a>',
        '<p title="{admin}players/player/{year}/">Player</p>',
    ],
)
def test_only_the_row_id_of_a_link_is_taken_out(shown: str) -> None:
    page = shown.format(year=YEAR, admin=reverse("admin:index"))

    assert str(YEAR) in without_row_ids(page)
