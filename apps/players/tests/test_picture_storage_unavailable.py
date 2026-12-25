"""The storage settings use with DEBUG off and no bucket refuses every
call, so queued deletions stay for a retry (#169, ADR 0107). Made-up keys
only."""

import secrets
from collections.abc import Callable

import pytest

from apps.players import pictures
from apps.players.models import PictureDeletion
from apps.players.storage import UnavailableStorage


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
