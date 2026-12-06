"""The daily picture sweep task's count and failure (#169, ADR 0107).
Made-up keys only."""

import secrets
from datetime import timedelta
from typing import NoReturn

import pytest
from django.core.files.storage import InMemoryStorage
from django.utils import timezone

from apps.players import pictures, tasks
from apps.players.models import PictureDeletion
from apps.players.tests.picture_support import picture_storage, stored_names

__all__ = ["picture_storage"]

pytestmark = pytest.mark.django_db


def test_it_counts_drained_rows_and_swept_keys(
    picture_storage: InMemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    PictureDeletion.objects.create(key=secrets.token_hex(16))
    pictures.save_objects(secrets.token_hex(16), {128: b"x", 512: b"y"})
    later = timezone.now() + timedelta(days=2)
    monkeypatch.setattr(timezone, "now", lambda: later)

    assert tasks.sweep_profile_pictures() == 2
    assert stored_names(picture_storage) == set()


def test_a_failed_deletion_fails_after_the_sweep(
    picture_storage: InMemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    PictureDeletion.objects.create(key=secrets.token_hex(16))
    swept: list[bool] = []

    def fails(key: str) -> NoReturn:
        raise OSError("made-up storage failure")

    def sweep(now: object = None) -> int:
        swept.append(True)
        return 0

    monkeypatch.setattr(pictures, "delete_objects", fails)
    monkeypatch.setattr(pictures, "sweep_unnamed", sweep)

    with pytest.raises(pictures.PictureStorageError):
        tasks.sweep_profile_pictures()

    assert swept == [True]
