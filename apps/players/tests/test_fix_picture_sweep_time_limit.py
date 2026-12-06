"""The daily sweep stops at Celery's soft time limit (#169 review round
3). Its per-key error handling must not swallow ``SoftTimeLimitExceeded``,
whether the limit hits while it reads a modified time or while it
deletes, or a long sweep runs on to the hard limit. Made-up keys only."""

import secrets
from datetime import datetime, timedelta

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from django.core.files.base import ContentFile
from django.core.files.storage import InMemoryStorage
from django.utils import timezone

from apps.players import pictures

pytestmark = pytest.mark.django_db


class _SlowTimes(InMemoryStorage):
    """The soft time limit hits while a modified time is read."""

    def get_modified_time(self, name: str) -> datetime:
        raise SoftTimeLimitExceeded


def _stored(storage: InMemoryStorage) -> None:
    key = secrets.token_hex(16)
    for size in pictures.SIZES:
        storage.save(f"pictures/{key}/{size}.webp", ContentFile(b"made-up"))


def test_the_limit_while_reading_a_time_stops_the_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _SlowTimes()
    _stored(storage)
    monkeypatch.setattr(pictures, "picture_storage", lambda: storage)

    with pytest.raises(SoftTimeLimitExceeded):
        pictures.sweep_unnamed(now=timezone.now() + timedelta(days=2))


def test_the_limit_while_deleting_stops_the_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = InMemoryStorage()
    _stored(storage)
    monkeypatch.setattr(pictures, "picture_storage", lambda: storage)

    def slow_delete(key: str) -> None:
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(pictures, "delete_objects", slow_delete)

    with pytest.raises(SoftTimeLimitExceeded):
        pictures.sweep_unnamed(now=timezone.now() + timedelta(days=2))
