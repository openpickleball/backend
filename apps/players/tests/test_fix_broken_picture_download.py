"""A picture download that stalls or breaks is counted (#820). boto3 raises
its own error for it, which holds the real one. Made-up errors only."""

import secrets
from typing import Any

import pytest
from botocore.exceptions import IncompleteReadError, ReadTimeoutError
from s3transfer.exceptions import RetriesExceededError

from apps.players import pictures
from config import service_calls
from config.service_calls import Result, Service

URL = "https://made-up.example.org/bucket/key"
CUT_SHORT = IncompleteReadError(actual_bytes=1, expected_bytes=2)


@pytest.mark.parametrize(
    ("error", "result"),
    [
        (
            RetriesExceededError(ReadTimeoutError(endpoint_url=URL)),
            Result.TIMEOUT,
        ),
        (RetriesExceededError(TimeoutError()), Result.TIMEOUT),
        (RetriesExceededError(ConnectionResetError()), Result.NO_CONNECTION),
        (RetriesExceededError(CUT_SHORT), Result.NO_CONNECTION),
        (RetriesExceededError(None), None),
        (CUT_SHORT, Result.NO_CONNECTION),
        (TimeoutError(), Result.TIMEOUT),
        (ConnectionResetError(), Result.NO_CONNECTION),
        (OSError(), None),
    ],
    ids=repr,
)
def test_a_broken_download_is_counted(
    monkeypatch: pytest.MonkeyPatch, error: Exception, result: Result | None
) -> None:
    recorded: list[Any] = []

    class Storage:
        def open(self, name: str, mode: str) -> Any:
            raise error

    monkeypatch.setattr(pictures, "picture_storage", Storage)
    monkeypatch.setattr(
        service_calls,
        "record",
        lambda service, result, took: recorded.append((service, result)),
    )

    with pytest.raises(pictures.PictureStorageError):
        pictures.read_object(secrets.token_hex(16), pictures.SIZES[0])

    assert recorded == [(Service.PICTURES, result)]
