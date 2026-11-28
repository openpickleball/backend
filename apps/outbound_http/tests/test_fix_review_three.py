"""Context leaks, 3xx bodies, duplicate headers, the 6to4 relay, and a
failed descriptor duplicate."""

import errno
import ipaddress
import logging
import socket
import threading

import pytest
import urllib3
from django.test import override_settings

from apps.outbound_http import client
from apps.outbound_http.addresses import is_allowed_address
from apps.outbound_http.client import (
    FailureReason,
    OutboundHTTPError,
    OutboundRequestFailed,
    request,
)

from .conftest import FakeDNS, FakePoolFactory, FakeResponse, addrinfo

HOOK = "https://hooks.example.com/deliver/s3cr3t-path?token=t0ken-value"


@pytest.fixture(autouse=True)
def public_answer(dns: FakeDNS) -> None:
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14")


def _assert_urllib3_logs_still_reach_caplog(caplog: pytest.LogCaptureFixture) -> None:
    logging.getLogger("urllib3.connectionpool").warning("made-up record outside")
    assert "made-up record outside" in caplog.text


def test_a_timer_that_cannot_start_leaks_no_context(
    monkeypatch: pytest.MonkeyPatch,
    pool: FakePoolFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def refuse(self: threading.Timer) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Timer, "start", refuse)
    with pytest.raises(OutboundHTTPError) as caught:
        request("GET", HOOK)

    assert isinstance(caught.value, OutboundRequestFailed)
    assert caught.value.reason is FailureReason.CONNECTION
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__ is True
    assert client._IN_REQUEST.get() is False
    assert client._DEADLINE.get() is None
    assert pool.closed == len(pool.created)
    _assert_urllib3_logs_still_reach_caplog(caplog)


def test_an_error_in_cleanup_still_resets_the_context(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class SoftTimeLimit(Exception):
        pass

    def interrupted(self: object) -> None:
        raise SoftTimeLimit

    monkeypatch.setattr(client._Deadline, "cancel", interrupted)
    with pytest.raises(SoftTimeLimit):
        request("GET", HOOK)

    assert client._IN_REQUEST.get() is False
    assert client._DEADLINE.get() is None
    _assert_urllib3_logs_still_reach_caplog(caplog)


def test_an_error_in_the_exchange_resets_the_context(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class SoftTimeLimit(Exception):
        pass

    def interrupted(*args: object, **kwargs: object) -> None:
        raise SoftTimeLimit

    monkeypatch.setattr(client, "_exchange", interrupted)
    with pytest.raises(SoftTimeLimit):
        request("GET", HOOK)

    assert client._IN_REQUEST.get() is False
    assert client._DEADLINE.get() is None
    _assert_urllib3_logs_still_reach_caplog(caplog)


@override_settings(OUTBOUND_HTTP_MAX_RESPONSE_BYTES=10)
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize(
    "headers",
    [{"content-length": "999999", "location": "/next"}, {"location": "/next"}],
)
def test_a_redirect_is_returned_without_its_body(
    status: int, headers: dict[str, str], pool: FakePoolFactory
) -> None:
    pool.response = FakeResponse(status=status, headers=headers, body=b"x" * 50)

    response = request("POST", HOOK, body=b"{}")

    assert response.status == status
    assert response.headers["location"] == "/next"
    assert response.body == b""
    assert pool.response._offset == 0


@pytest.mark.parametrize(
    "names",
    [
        ("Authorization", "authorization"),
        ("X-Sig", "X-SIG"),
        ("x-sig", "X-Sig"),
    ],
)
def test_header_names_that_differ_only_in_case_are_refused(
    names: tuple[str, str], pool: FakePoolFactory
) -> None:
    headers = {names[0]: "secret-one-q7", names[1]: "secret-two-q7"}
    with pytest.raises(ValueError, match="header name or value") as caught:
        request("GET", HOOK, headers=headers)
    assert "secret" not in str(caught.value)
    assert caught.value.__context__ is None
    assert pool.created == []


@pytest.mark.parametrize("address", ["192.88.99.1", "192.88.99.0", "192.88.99.255"])
def test_the_6to4_relay_anycast_range_is_refused(address: str) -> None:
    assert is_allowed_address(ipaddress.IPv4Address(address)) is False


def test_a_failed_descriptor_duplicate_closes_the_socket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No connection is made: the parent's _new_conn is replaced by one
    # that returns an unconnected socket.
    made: list[socket.socket] = []

    def unconnected(self: urllib3.connection.HTTPSConnection) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        made.append(sock)
        return sock

    def no_handles(self: socket.socket) -> socket.socket:
        raise OSError(errno.EMFILE, "Too many open files")

    monkeypatch.setattr(urllib3.connection.HTTPSConnection, "_new_conn", unconnected)
    monkeypatch.setattr(socket.socket, "dup", no_handles)
    connection = client._DeadlineHTTPSConnection("127.0.0.1", 443)
    token = client._DEADLINE.set(client._Deadline(5))
    try:
        with pytest.raises(OutboundRequestFailed) as caught:
            connection._new_conn()
    finally:
        client._DEADLINE.reset(token)

    assert caught.value.reason is FailureReason.CONNECTION
    assert caught.value.__suppress_context__ is True
    assert "Too many" not in str(caught.value)
    assert len(made) == 1
    assert made[0].fileno() == -1
