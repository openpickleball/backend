"""A bucket that does not exist is a failure of the picture storage, and not
a missing picture (#820). Made-up keys and errors only."""

import secrets
from typing import Any

import pytest
from botocore.exceptions import ClientError

from apps.players import pictures
from config import service_calls
from config.service_calls import Result, Service


@pytest.mark.parametrize(
    ("code", "result"),
    [
        ("NoSuchBucket", Result.REFUSED),
        ("MadeUp", Result.REFUSED),
        ("404", Result.SUCCESS),
        ("NoSuchKey", Result.SUCCESS),
        ("NotFound", Result.SUCCESS),
    ],
)
def test_only_a_missing_object_is_a_normal_answer(
    monkeypatch: pytest.MonkeyPatch, code: str, result: Result
) -> None:
    recorded: list[Any] = []

    class Storage:
        def save(self, name: str, content: Any) -> str:
            raise ClientError(
                {
                    "Error": {"Code": code, "Message": "Made up"},
                    "ResponseMetadata": {"HTTPStatusCode": 404},
                },
                "PutObject",
            )

    monkeypatch.setattr(pictures, "picture_storage", Storage)
    monkeypatch.setattr(
        service_calls,
        "record",
        lambda service, result, took: recorded.append((service, result)),
    )

    with pytest.raises(pictures.PictureStorageError):
        pictures.save_objects(secrets.token_hex(16), {pictures.SIZES[0]: b"made up"})

    assert recorded == [(Service.PICTURES, result)]
