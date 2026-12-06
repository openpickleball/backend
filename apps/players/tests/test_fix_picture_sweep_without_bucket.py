"""The daily sweep is quiet without a bucket until a deletion waits
(#169 review round 2).

Production runs with DEBUG off and no bucket while pictures are off, so
the picture storage refuses every call. With no ``PictureDeletion`` row
there is nothing stored to sweep, and the beat task must not fail every
day. With a row waiting, a face may be stranded, and it still fails.
Made-up keys only."""

import secrets

import pytest

from apps.players import pictures, tasks
from apps.players.models import PictureDeletion
from apps.players.storage import UnavailableStorage

pytestmark = pytest.mark.django_db


@pytest.fixture
def unavailable(monkeypatch: pytest.MonkeyPatch) -> UnavailableStorage:
    storage = UnavailableStorage()
    monkeypatch.setattr(pictures, "picture_storage", lambda: storage)
    return storage


def test_no_waiting_deletion_sweeps_nothing_quietly(
    unavailable: UnavailableStorage,
) -> None:
    assert tasks.sweep_profile_pictures() == 0


def test_a_waiting_deletion_still_fails(unavailable: UnavailableStorage) -> None:
    row = PictureDeletion.objects.create(key=secrets.token_hex(16))

    with pytest.raises(pictures.PictureStorageError):
        tasks.sweep_profile_pictures()

    row.refresh_from_db()
    assert row.attempts == 1
