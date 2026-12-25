"""The picture deletion task retries when a delete fails, and never
swallows Celery's soft time limit (#169 review). Made-up keys only."""

import secrets
from typing import NoReturn

import pytest
from celery.exceptions import Retry, SoftTimeLimitExceeded

from apps.players import pictures, tasks
from apps.players.models import PictureDeletion

pytestmark = pytest.mark.django_db


def test_the_task_retries_while_a_delete_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Eager mode with propagation raises Retry instead of running the
    # retries, so this checks the first retry and the task's settings.
    row = PictureDeletion.objects.create(key=secrets.token_hex(16))

    def fails(key: str) -> NoReturn:
        raise OSError("the storage failed")

    monkeypatch.setattr(pictures, "delete_objects", fails)

    with pytest.raises(Retry):
        tasks.delete_removed_pictures.apply()

    row.refresh_from_db()
    assert row.attempts == 1
    task = tasks.delete_removed_pictures
    # Celery sets these on the task class; its stubs do not name them.
    assert pictures.PictureStorageError in getattr(task, "autoretry_for", ())
    assert getattr(task, "retry_backoff", False) is True
    assert task.max_retries == 5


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
