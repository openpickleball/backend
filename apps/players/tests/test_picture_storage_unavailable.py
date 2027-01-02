"""The storage settings use with DEBUG off and no bucket refuses every
call, so queued deletions stay for a retry (#169, ADR 0107). Made-up keys
only."""

import secrets
from collections.abc import Callable

import pytest
from django.core.cache import cache
from django.test import Client

from apps.players import pictures
from apps.players.models import PictureDeletion
from apps.players.storage import UnavailableStorage
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import jpeg_upload


def test_every_call_raises_the_fixed_error() -> None:
    storage = UnavailableStorage()

    calls: list[Callable[[], object]] = [
        lambda: storage.open("pictures/x/512.webp"),
        lambda: storage.delete("pictures/x/512.webp"),
        lambda: storage.listdir("pictures"),
        lambda: storage.get_modified_time("pictures/x/512.webp"),
    ]
    for call in calls:
        with pytest.raises(pictures.PictureStorageError):
            call()


@pytest.mark.django_db
def test_a_queued_deletion_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    storage = UnavailableStorage()
    monkeypatch.setattr(pictures, "picture_storage", lambda: storage)
    row = PictureDeletion.objects.create(key=secrets.token_hex(16))

    with pytest.raises(pictures.PictureStorageError):
        pictures.delete_removed()

    row.refresh_from_db()
    assert row.attempts == 1


@pytest.mark.django_db
def test_an_upload_is_503_and_keeps_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """As production runs with no bucket set: never local files."""
    monkeypatch.setattr(pictures, "picture_storage", UnavailableStorage)
    cache.clear()
    player = PlayerFactory.create()
    client = Client()
    client.force_login(player.account)

    response = client.post("/api/v1/me/player/picture", {"file": jpeg_upload()})

    assert response.status_code == 503
    assert response.json()["message"] == pictures.STORAGE_FAILED_MESSAGE
    player.refresh_from_db()
    assert (player.picture_key, player.picture_version) == ("", "")
    assert not PictureDeletion.objects.exists()
    # The player may still upload once the storage is back.
    me = client.get("/api/v1/me/player").json()
    assert (me["picture"], me["picture_upload_allowed"]) == (None, True)
