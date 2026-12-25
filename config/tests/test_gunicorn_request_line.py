"""The real gunicorn's request line limit (#72).

A partner re-checks a full bulk request with one GET of the match list,
100 external IDs in the query string (``list_partner_matches``). gunicorn
answers a request line over ``limit_request_line`` with its own 414
before Django runs, so Django's test client cannot see the limit. These
tests start the real gunicorn with gunicorn.conf.py and send raw bytes.

No token is sent: the operation's auth refuses the request with Django's
401 ``ErrorResponse`` before any database read, so the made-up
production-like settings, whose database is unreachable, are enough.
"""

import socket
import subprocess
import time
from collections.abc import Iterator

import pytest

from apps.matches.partner_reads import (
    EXTERNAL_ID_FILTER_ID_LENGTH,
    PARTNER_EXTERNAL_ID_FILTER_MAX,
    REQUEST_LINE_MAX,
)
from config.tests.test_gunicorn_startup import BASE_DIR, GUNICORN
from config.tests.test_settings import PRODUCTION_LIKE, _env

HOST = "127.0.0.1"
PATH = "/api/v1/partner/matches"
STARTUP_SECONDS = 60


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((HOST, 0))
        port: int = probe.getsockname()[1]
        return port


def _wait_for(process: subprocess.Popen[bytes], port: int) -> None:
    deadline = time.monotonic() + STARTUP_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError("gunicorn exited before it served")
        try:
            with socket.create_connection((HOST, port), timeout=1):
                return
        except OSError:
            time.sleep(0.2)
    raise AssertionError("gunicorn did not open its port")


@pytest.fixture(scope="module")
def server() -> Iterator[int]:
    """The real gunicorn, one worker, on a free port."""
    port = _free_port()
    env = _env(PRODUCTION_LIKE)
    env.update(PORT=str(port), WEB_CONCURRENCY="1")
    process = subprocess.Popen(
        [str(GUNICORN), "--bind", f"{HOST}:{port}"],
        cwd=BASE_DIR,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for(process, port)
        yield port
    finally:
        process.terminate()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=30)


def _target(id_length: int, count: int = PARTNER_EXTERNAL_ID_FILTER_MAX) -> str:
    """The list's path with ``count`` distinct external IDs of
    ``id_length`` ASCII characters each."""
    ids = [f"{index:03d}".ljust(id_length, "x") for index in range(count)]
    return PATH + "?" + "&".join(f"external_id={value}" for value in ids)


def _request_line(target: str) -> str:
    return f"GET {target} HTTP/1.1"


def _send(port: int, target: str) -> tuple[int, bytes]:
    request = (
        f"{_request_line(target)}\r\n"
        "Host: api.example.org\r\n"
        "X-Forwarded-Proto: https\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    with socket.create_connection((HOST, port), timeout=30) as connection:
        connection.sendall(request)
        chunks = []
        while chunk := connection.recv(65536):
            chunks.append(chunk)
    response = b"".join(chunks)
    status = int(response.split(b" ", 2)[1])
    return status, response.partition(b"\r\n\r\n")[2]


def _padded(length: int) -> str:
    """A target whose request line is exactly ``length`` bytes."""
    base = _target(EXTERNAL_ID_FILTER_ID_LENGTH)
    missing = length - len(_request_line(base))
    assert missing >= 0
    return base + "&external_id=" + "y" * (missing - len("&external_id="))


def test_the_documented_id_length_fills_the_request_line() -> None:
    full = len(_request_line(_target(EXTERNAL_ID_FILTER_ID_LENGTH)))
    longer = len(_request_line(_target(EXTERNAL_ID_FILTER_ID_LENGTH + 1)))
    assert full <= REQUEST_LINE_MAX < longer


def test_100_ids_at_the_documented_length_reach_django(server: int) -> None:
    status, body = _send(server, _target(EXTERNAL_ID_FILTER_ID_LENGTH))

    assert status == 401
    assert b'"code": "unauthorized"' in body


def test_a_request_line_at_the_limit_reaches_django(server: int) -> None:
    status, body = _send(server, _padded(REQUEST_LINE_MAX))

    assert status == 401
    assert b'"code": "unauthorized"' in body


def test_a_request_line_over_the_limit_gets_gunicorns_414(server: int) -> None:
    status, body = _send(server, _padded(REQUEST_LINE_MAX + 1))

    assert status == 414
    assert b"unauthorized" not in body
