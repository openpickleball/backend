"""The daily sweep survives the errors an S3 storage raises (#169 review).

``S3Storage.get_modified_time`` raises botocore's ``ClientError``, not
``FileNotFoundError``, for a missing object, and any other storage error
for one key must not stop the sweep. A key a Player names costs no
request. Made-up keys only."""

import logging
import secrets
from datetime import datetime, timedelta
from typing import Any

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import InMemoryStorage
from django.utils import timezone

from apps.players import pictures
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import stored_names

pytestmark = pytest.mark.django_db


class ClientError(Exception):
    """Stands in for botocore's: its text holds the object's URL and key."""

    def __init__(self, code: str, name: str) -> None:
        super().__init__(f"An error occurred ({code}) for https://bucket/{name}")


class _S3Like(InMemoryStorage):
    """Raises ``ClientError`` as S3 does, and counts every time request."""

    def __init__(self, broken: str) -> None:
        super().__init__()
        self.broken = broken
        self.asked: list[str] = []

    def get_modified_time(self, name: str) -> datetime:
        self.asked.append(name)
        if self.broken in name:
            raise ClientError("500", name)
        if not self.exists(name):
            raise ClientError("404", name)
        modified: datetime = super().get_modified_time(name)
        return modified


def _store(storage: InMemoryStorage, key: str, *sizes: int) -> None:
    for size in sizes:
        storage.save(f"pictures/{key}/{size}.webp", ContentFile(b"made-up"))


def test_the_sweep_survives_missing_objects_and_errors(
    monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    named, one_left, both, broken = (secrets.token_hex(16) for _ in range(4))
    storage = _S3Like(broken)
    monkeypatch.setattr(pictures, "picture_storage", lambda: storage)
    _store(storage, named, 128, 512)
    _store(storage, one_left, 128)
    _store(storage, both, 128, 512)
    _store(storage, broken, 128, 512)
    player = PlayerFactory.create()
    Player.objects.filter(pk=player.pk).update(
        picture_key=named, picture_version=secrets.token_hex(16)
    )
    later = timezone.now() + timedelta(days=2)

    with caplog.at_level(logging.INFO):
        deleted = pictures.sweep_unnamed(now=later)

    assert deleted == 2
    assert stored_names(storage) == {
        f"pictures/{named}/128.webp",
        f"pictures/{named}/512.webp",
        f"pictures/{broken}/128.webp",
        f"pictures/{broken}/512.webp",
    }
    assert not [name for name in storage.asked if named in name]
    assert broken not in caplog.text
    assert "ClientError" in caplog.text
