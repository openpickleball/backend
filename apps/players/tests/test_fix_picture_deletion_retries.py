"""The picture deletion task retries when a delete fails, and never
swallows Celery's soft time limit (#169 review). Made-up keys only."""

import contextlib
import secrets
from typing import NoReturn

import pytest
from celery.exceptions import SoftTimeLimitExceeded

from apps.players import pictures, tasks
from apps.players.models import PictureDeletion

pytestmark = pytest.mark.django_db


def test_the_task_retries_while_a_delete_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = PictureDeletion.objects.create(key=secrets.token_hex(16))
    calls: list[str] = []

    def fails(key: str) -> NoReturn:
        calls.append(key)
        raise OSError("the storage failed")

    monkeypatch.setattr(pictures, "delete_objects", fails)

    # Eager mode raises the last failure once the retries run out.
    with contextlib.suppress(Exception):
        tasks.delete_removed_pictures.apply()

    max_retries = tasks.delete_removed_pictures.max_retries
    assert max_retries
    assert len(calls) == 1 + max_retries
    row.refresh_from_db()
    assert row.attempts == 1 + max_retries


def test_the_soft_time_limit_is_never_swallowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = PictureDeletion.objects.create(key=secrets.token_hex(16))

    def times_out(key: str) -> NoReturn:
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(pictures, "delete_objects", times_out)

    with pytest.raises(SoftTimeLimitExceeded):
        pictures.delete_removed()

    assert PictureDeletion.objects.filter(pk=row.pk).exists()
