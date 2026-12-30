"""The cleanup after a failed upload does not hide the failure (#820).

A picture storage can refuse every upload and still answer a delete: when its
bucket does not exist, django-storages takes the 404 for a missing object.
Made-up pictures and errors only.
"""

from typing import Any

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from apps.players import pictures
from config import service_calls
from config.service_calls import Result, Service, State

NOW = 1_767_000_123
IMAGES = {size: b"made up" for size in pictures.SIZES}


def _refused() -> ClientError:
    return ClientError(
        {
            "Error": {"Code": "NoSuchBucket", "Message": "Made up"},
            "ResponseMetadata": {"HTTPStatusCode": 404},
        },
        "PutObject",
    )


class _Storage:
    """Raises ``save_error`` and ``delete_error``, when they are set."""

    def __init__(self) -> None:
        self.save_error: Exception | None = None
        self.delete_error: Exception | None = None
        self.saved_as: str | None = None
        self.deleted: list[str] = []

    def save(self, name: str, content: Any) -> str:
        if self.save_error is not None:
            raise self.save_error
        return self.saved_as or name

    def delete(self, name: str) -> None:
        self.deleted.append(name)
        if self.delete_error is not None:
            raise self.delete_error


@pytest.fixture
def storage(monkeypatch: pytest.MonkeyPatch) -> _Storage:
    fresh = _Storage()
    monkeypatch.setattr(pictures, "picture_storage", lambda: fresh)
    monkeypatch.setattr(service_calls, "is_on", lambda service: True)
    monkeypatch.setattr(service_calls, "_time", lambda: NOW)
    return fresh


def _upload() -> None:
    with pictures.new_picture(IMAGES):
        pass


def _counted() -> dict[str, int]:
    [counts], _ = service_calls.read_counts([NOW])
    return {name: n for name, n in counts.items() if "ms" not in name}


@pytest.mark.django_db
@pytest.mark.parametrize(
    "delete_error", [None, EndpointConnectionError(endpoint_url="https://made.up")]
)
def test_refused_uploads_stay_failures_after_their_cleanup(
    storage: _Storage, delete_error: Exception | None
) -> None:
    storage.save_error = _refused()
    storage.delete_error = delete_error

    for _ in range(3):
        with pytest.raises(pictures.PictureStorageError) as raised:
            _upload()
        # The upload's own error, not one of the cleanup.
        assert any(entry.name == "save_objects" for entry in raised.traceback)

    assert storage.deleted
    assert service_calls.read_state()[Service.PICTURES] == State(
        last=NOW, success=None, failures=3, result=Result.REFUSED
    )
    assert _counted() == {"pictures:refused": 3}


@pytest.mark.django_db
def test_the_cleanup_of_a_change_that_is_undone_is_not_counted(
    storage: _Storage,
) -> None:
    with pytest.raises(ValueError, match="made up"), pictures.new_picture(IMAGES):
        raise ValueError("made up")

    assert len(storage.deleted) == len(IMAGES)
    assert _counted() == {"pictures:success": len(IMAGES)}


def test_the_cleanup_of_an_object_under_another_name_is_not_counted(
    storage: _Storage,
) -> None:
    storage.saved_as = "pictures/made-up"

    with pytest.raises(pictures.PictureStorageError):
        pictures.save_objects(pictures.new_token(), IMAGES)

    assert storage.deleted == ["pictures/made-up"]
    assert _counted() == {"pictures:success": 1}


def test_deleting_a_removed_picture_is_still_counted(storage: _Storage) -> None:
    pictures.delete_objects(pictures.new_token())

    assert _counted() == {"pictures:success": len(IMAGES)}
