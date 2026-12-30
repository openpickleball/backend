"""Each call to the picture storage is counted (#820, ADR 0165). The errors
are botocore's own classes. Made-up keys and errors only."""

import secrets
from datetime import datetime
from typing import Any

import pytest
from botocore.exceptions import (
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    NoCredentialsError,
    ReadTimeoutError,
    SSLError,
)
from celery.exceptions import SoftTimeLimitExceeded
from django.core.files.storage import InMemoryStorage

from apps.players import pictures
from apps.players.pictures import SIZES, PictureStorageError
from config import counters, service_calls
from config.service_calls import Result, Service

URL = "https://made-up.example.org/bucket/key"

type Recorded = list[tuple[Service, Result | None]]


class _Storage(InMemoryStorage):
    """Raises ``error`` from every call, when it is set."""

    error: Exception | None = None

    def _fail(self) -> None:
        if self.error is not None:
            raise self.error

    def save(self, *args: Any, **kwargs: Any) -> str:
        self._fail()
        name: str = super().save(*args, **kwargs)
        return name

    def open(self, *args: Any, **kwargs: Any) -> Any:
        self._fail()
        return super().open(*args, **kwargs)

    def delete(self, name: str) -> None:
        self._fail()
        super().delete(name)

    def get_modified_time(self, name: str) -> datetime:
        self._fail()
        modified: datetime = super().get_modified_time(name)
        return modified


@pytest.fixture
def storage(monkeypatch: pytest.MonkeyPatch) -> _Storage:
    fresh = _Storage()
    monkeypatch.setattr(pictures, "picture_storage", lambda: fresh)
    return fresh


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> Recorded:
    calls: Recorded = []

    def record(service: Service, result: Result | None, took: float) -> None:
        assert took >= 0
        calls.append((service, result))

    monkeypatch.setattr(service_calls, "record", record)
    return calls


def _client_error(status: int, code: str = "MadeUp") -> ClientError:
    return ClientError(
        {
            "Error": {"Code": code, "Message": URL},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        "PutObject",
    )


def test_each_operation_is_one_call(storage: _Storage, recorded: Recorded) -> None:
    key = secrets.token_hex(16)

    pictures.save_objects(key, {size: b"made up" for size in SIZES})
    pictures.read_object(key, SIZES[0])
    pictures._newest(storage, key)
    pictures.delete_objects(key)

    worked = (Service.PICTURES, Result.SUCCESS)
    assert recorded == [worked] * (3 * len(SIZES) + 1)


ERRORS: list[Any] = [
    (_client_error(403), Result.REFUSED),
    (_client_error(429), Result.RATE_LIMITED),
    (_client_error(503, "SlowDown"), Result.RATE_LIMITED),
    (_client_error(400, "ThrottlingException"), Result.RATE_LIMITED),
    (_client_error(500, "InternalError"), Result.SERVER_ERROR),
    (_client_error(200, "InternalError"), Result.SERVER_ERROR),
    (ConnectTimeoutError(endpoint_url=URL), Result.TIMEOUT),
    (ReadTimeoutError(endpoint_url=URL), Result.TIMEOUT),
    (EndpointConnectionError(endpoint_url=URL), Result.NO_CONNECTION),
    (ConnectionClosedError(endpoint_url=URL), Result.NO_CONNECTION),
    (SSLError(endpoint_url=URL, error="made up"), Result.NO_CONNECTION),
    (NoCredentialsError(), None),
    (ClientError({}, "PutObject"), None),
    (ValueError(URL), None),
]


@pytest.mark.parametrize(("error", "result"), ERRORS, ids=repr)
def test_a_failed_call_is_counted_and_raises_the_same_error(
    storage: _Storage, recorded: Recorded, error: Exception, result: Result | None
) -> None:
    storage.error = error

    with pytest.raises(PictureStorageError) as raised:
        pictures.read_object(secrets.token_hex(16), SIZES[0])

    assert recorded == [(Service.PICTURES, result)]
    assert raised.value.__suppress_context__


@pytest.mark.parametrize(
    "error", [FileNotFoundError(), _client_error(404, "NoSuchKey")], ids=repr
)
def test_a_missing_picture_is_a_normal_answer(
    storage: _Storage, recorded: Recorded, error: Exception
) -> None:
    storage.error = error

    with pytest.raises((FileNotFoundError, PictureStorageError)):
        pictures.read_object(secrets.token_hex(16), SIZES[0])

    assert recorded == [(Service.PICTURES, Result.SUCCESS)]


def test_the_age_of_a_picture_raises_what_the_storage_raised(
    storage: _Storage, recorded: Recorded
) -> None:
    storage.error = _client_error(500)

    with pytest.raises(ClientError):
        pictures._newest(storage, secrets.token_hex(16))

    assert recorded == [(Service.PICTURES, Result.SERVER_ERROR)] * len(SIZES)


@pytest.mark.parametrize("error", [SoftTimeLimitExceeded(), PictureStorageError()])
def test_a_time_limit_or_a_refusal_of_our_own_counts_nothing(
    storage: _Storage, recorded: Recorded, error: Exception
) -> None:
    storage.error = error

    with pytest.raises(type(error)):
        pictures.read_object(secrets.token_hex(16), SIZES[0])

    assert recorded == []


@pytest.mark.parametrize("failing", [False, True])
def test_a_time_limit_while_counting_ends_the_sweep_and_names_no_url(
    storage: _Storage, monkeypatch: pytest.MonkeyPatch, failing: bool
) -> None:
    """Celery logs an error with the one that it came from."""

    def write(*args: Any, **kwargs: Any) -> None:
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(service_calls, "is_on", lambda service: True)
    monkeypatch.setattr(counters, "write", write)
    storage.error = EndpointConnectionError(endpoint_url=URL) if failing else None

    with pytest.raises(SoftTimeLimitExceeded) as raised:
        pictures.delete_objects(secrets.token_hex(16))

    assert raised.value.__context__ is None


@pytest.mark.parametrize(("error", "result"), ERRORS, ids=repr)
def test_od18_broken_counters_change_no_error(
    storage: _Storage,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    result: Result | None,
) -> None:
    def write(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError

    monkeypatch.setattr(service_calls, "is_on", lambda service: True)
    monkeypatch.setattr(counters, "write", write)
    key = secrets.token_hex(16)
    pictures.save_objects(key, {SIZES[0]: b"made up"})

    assert pictures.read_object(key, SIZES[0]) == b"made up"
    storage.error = error
    with pytest.raises(PictureStorageError):
        pictures.read_object(key, SIZES[0])
