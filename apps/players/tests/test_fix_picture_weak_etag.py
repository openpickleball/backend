"""``If-None-Match`` on the picture route uses weak comparison over the
whole list (#169 review, RFC 9110 13.1.2), after the visibility check.
Made-up data only; Pillow makes every image."""

import pytest
from django.core.files.storage import InMemoryStorage
from django.test import Client

from apps.players.models import Player, PlayerPrivacy, Visibility
from apps.players.pictures import picture_url, set_picture
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import (
    jpeg_upload,
    picture_storage,
    pictures_on,
)

__all__ = ["picture_storage", "pictures_on"]

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("commit_after_each_request"),
]


def _with_picture() -> tuple[Player, Client, str]:
    player = PlayerFactory.create()
    set_picture(player=player, actor=player.account, file=jpeg_upload())
    client = Client()
    client.force_login(player.account)
    first = client.get(picture_url(player, 512))
    assert first.status_code == 200
    return player, client, str(first["ETag"])


@pytest.mark.parametrize(
    "header",
    [
        "W/{tag}",
        '"made-up-other", {tag}',
        '"made-up-other",W/{tag}',
        "*",
    ],
)
def test_a_weak_or_listed_match_gives_304(
    pictures_on: InMemoryStorage, header: str
) -> None:
    player, client, tag = _with_picture()

    response = client.get(
        picture_url(player, 512), HTTP_IF_NONE_MATCH=header.format(tag=tag)
    )

    assert response.status_code == 304
    assert response["ETag"] == tag


def test_no_match_gives_the_picture(pictures_on: InMemoryStorage) -> None:
    player, client, _tag = _with_picture()

    response = client.get(picture_url(player, 512), HTTP_IF_NONE_MATCH='"made-up"')

    assert response.status_code == 200


def test_visibility_comes_first(pictures_on: InMemoryStorage) -> None:
    player, _client, tag = _with_picture()
    PlayerPrivacy.objects.filter(player=player).update(
        picture_visibility=Visibility.PRIVATE
    )
    other = Client()
    other.force_login(PlayerFactory.create().account)

    response = other.get(picture_url(player, 512), HTTP_IF_NONE_MATCH=f"W/{tag}")

    assert response.status_code == 404
