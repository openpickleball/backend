"""``request(read_body=False)`` (#86): the status and headers are the answer.

A webhook's receiver says yes with its status. Reading what follows would
let it hold the worker, and a body that is too long or too slow would turn
a yes into an error and send the event twice.
"""

import contextlib
import ssl
import time
from collections.abc import Callable

import pytest
from django.test import override_settings

from apps.outbound_http.client import (
    FailureReason,
    OutboundRequestFailed,
    ResponseTooLarge,
    request,
)

from . import test_fix_loopback as real_server
from .conftest import FakeDNS, FakePoolFactory, FakeResponse, addrinfo
from .test_fix_loopback import Certs, Script

HOOK = "https://hooks.example.com/deliver/s3cr3t-path"

certs = real_server.certs
loopback = real_server.loopback


@pytest.mark.parametrize("status", [200, 400, 500])
def test_the_body_is_left_unread_and_the_connection_closed(
    status: int, dns: FakeDNS, pool: FakePoolFactory
) -> None:
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14")
    pool.response = FakeResponse(
        status=status, headers={"Retry-After": "7"}, body=b"never read"
    )

    response = request("POST", HOOK, body=b"{}", read_body=False)

    assert (response.status, response.body) == (status, b"")
    assert response.headers["retry-after"] == "7"
    assert pool.response.unread == b"never read"
    assert pool.response.closed
    assert pool.closed == 1


def test_a_body_past_the_limit_is_still_an_answer(
    dns: FakeDNS, pool: FakePoolFactory
) -> None:
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14")
    pool.response = FakeResponse(
        status=200, headers={"content-length": "5000000"}, body=b"x" * 100
    )

    with override_settings(OUTBOUND_HTTP_MAX_RESPONSE_BYTES=10):
        assert request("POST", HOOK, read_body=False).status == 200
        with pytest.raises(ResponseTooLarge):
            request("POST", HOOK)


def _endless_body(conn: ssl.SSLSocket) -> None:
    real_server._read_request_head(conn)
    conn.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
    with contextlib.suppress(OSError):
        for _ in range(100):
            conn.sendall(b"1\r\nx\r\n")
            time.sleep(0.05)


def _silent_body(conn: ssl.SSLSocket) -> None:
    real_server._read_request_head(conn)
    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n")
    with contextlib.suppress(OSError):
        conn.recv(1)


@pytest.mark.parametrize("script", [_endless_body, _silent_body])
def test_a_slow_body_does_not_hold_the_request(
    script: Script, loopback: Callable[[int], None], certs: Certs
) -> None:
    with real_server._serve(certs, script) as server:
        loopback(server.port)
        started = time.monotonic()
        with override_settings(
            OUTBOUND_HTTP_ALLOWED_PORTS=(server.port,),
            OUTBOUND_HTTP_TOTAL_TIMEOUT_SECONDS=3,
        ):
            response = request("POST", real_server._url(server.port), read_body=False)
        elapsed = time.monotonic() - started
        # The receiver sees the connection end at once too.
        server.thread.join(timeout=2)
        assert not server.thread.is_alive()
    assert (response.status, response.body) == (200, b"")
    assert elapsed < 1.5


def test_the_total_deadline_still_covers_the_headers(
    loopback: Callable[[int], None], certs: Certs
) -> None:
    with real_server._serve(certs, real_server._drip_headers) as server:
        loopback(server.port)
        with (
            override_settings(
                OUTBOUND_HTTP_ALLOWED_PORTS=(server.port,),
                OUTBOUND_HTTP_TOTAL_TIMEOUT_SECONDS=0.5,
            ),
            pytest.raises(OutboundRequestFailed) as caught,
        ):
            request("POST", real_server._url(server.port), read_body=False)
    assert caught.value.reason is FailureReason.TIMEOUT
