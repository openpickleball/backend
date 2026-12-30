"""A picture storage that never answers ends in time and is counted (#820).

A request that waits longer than gunicorn's 30 seconds ends with its worker,
so nobody would count it. The server here is a local socket that takes
connections and says nothing. Made-up keys only.
"""

import secrets
import socket
import time
from collections.abc import Iterator
from typing import Any

import pytest
from botocore.config import Config
from django.utils.module_loading import import_string

from apps.players import pictures
from config import service_calls, settings
from config.service_calls import Result, Service

# The real limits would take 10 seconds.
SHORTER = 20


@pytest.fixture
def silent_port() -> Iterator[int]:
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield server.getsockname()[1]


def _options(monkeypatch: pytest.MonkeyPatch, port: int) -> dict[str, Any]:
    for name, value in {
        "BUCKET": "made-up",
        "REGION": "nyc3",
        "ENDPOINT_URL": f"http://127.0.0.1:{port}",
        "ACCESS_KEY_ID": "MADEUPKEYID",
        "SECRET_ACCESS_KEY": "made-up",
    }.items():
        monkeypatch.setenv(f"PROFILE_PICTURES_{name}", value)
    options: dict[str, Any] = settings._profile_pictures_storage(debug=True)["OPTIONS"]
    return options


def test_a_storage_that_never_answers_is_a_timeout(
    monkeypatch: pytest.MonkeyPatch, silent_port: int
) -> None:
    options = _options(monkeypatch, silent_port)
    limits = options.get("client_config") or Config()
    options["client_config"] = limits.merge(
        Config(
            connect_timeout=limits.connect_timeout / SHORTER,
            read_timeout=limits.read_timeout / SHORTER,
        )
    )
    storage = import_string("storages.backends.s3.S3Storage")(**options)
    recorded: list[tuple[Service, Result | None]] = []
    monkeypatch.setattr(pictures, "picture_storage", lambda: storage)
    monkeypatch.setattr(
        service_calls,
        "record",
        lambda service, result, took: recorded.append((service, result)),
    )

    began = time.monotonic()
    with pytest.raises(pictures.PictureStorageError):
        pictures.read_object(secrets.token_hex(16), pictures.SIZES[0])

    # Two tries of 0.25 seconds, and up to a second between them.
    assert time.monotonic() - began < 5
    assert recorded == [(Service.PICTURES, Result.TIMEOUT)]


def test_a_call_with_its_retry_ends_well_inside_30_seconds(
    monkeypatch: pytest.MonkeyPatch, silent_port: int
) -> None:
    options = _options(monkeypatch, silent_port)

    client, transfer = options.get("client_config"), options.get("transfer_config")

    assert client is not None
    assert transfer is not None
    assert (client.connect_timeout, client.read_timeout) == (3, 5)
    assert client.retries == {"total_max_attempts": 2, "mode": "standard"}
    assert transfer.num_download_attempts == 1
    assert transfer.use_threads is True
