"""A player changes only their own picture and reads only their own signup
details (#978). Made-up data only.
"""

from collections.abc import Iterator
from typing import TYPE_CHECKING

import pytest
from allauth.account.models import EmailAddress
from django.core.cache import cache
from django.core.files.storage import InMemoryStorage
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.players.models import Player, SignupHold
from apps.players.signup import SignupDetails, store_signup_hold
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import (
    jpeg_upload,
    picture_storage,
    pictures_on,
    stored_names,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

__all__ = ["picture_storage", "pictures_on"]

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("commit_after_each_request"),
]

PICTURE = "/api/v1/me/player/picture"
SIGNUP_DETAILS = "/api/v1/me/signup-details"


@pytest.fixture(autouse=True)
def _clear_throttles() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _client(account: "_User") -> Client:
    client = Client()
    client.force_login(account)
    return client


def _with_picture() -> tuple[Player, Client]:
    player = PlayerFactory.create()
    client = _client(player.account)
    assert client.post(PICTURE, {"file": jpeg_upload()}).status_code == 200
    player.refresh_from_db()
    return player, client


def test_a_picture_change_leaves_another_players_picture(
    pictures_on: InMemoryStorage,
) -> None:
    theirs, _ = _with_picture()
    mine, client = _with_picture()
    key, files = theirs.picture_key, stored_names(pictures_on)
    their_files = {name for name in files if str(key) in name}
    assert their_files

    replaced = client.post(PICTURE, {"file": jpeg_upload("blue")})

    assert replaced.status_code == 200
    old_key = mine.picture_key
    mine.refresh_from_db()
    assert mine.picture_key != old_key
    theirs.refresh_from_db()
    assert theirs.picture_key == key
    assert their_files <= stored_names(pictures_on)

    assert client.delete(PICTURE).status_code in {200, 204}

    mine.refresh_from_db()
    theirs.refresh_from_db()
    assert not mine.picture_key
    assert theirs.picture_key == key
    assert stored_names(pictures_on) == their_files


def _verified() -> "_User":
    account: _User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    return account


def test_signup_details_are_read_only_by_their_own_account() -> None:
    theirs, mine = _verified(), _verified()
    details = SignupDetails(1984, 4, "womens", "Robin", "Quillfeather", "", "")
    store_signup_hold(theirs, details)

    shown = _client(theirs).get(SIGNUP_DETAILS)
    refused = _client(mine).get(SIGNUP_DETAILS)

    assert shown.status_code == 200
    assert shown.json()["last_name"] == "Quillfeather"
    assert refused.status_code == 404
    assert "Quillfeather" not in refused.content.decode()
    assert SignupHold.objects.filter(account=theirs).count() == 1
