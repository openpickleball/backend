"""The one exception to the client's rules (#88, ADR 0138): in a sandbox, a
caller that asks for it may reach ``http://host.docker.internal:<port>``,
the partner's own machine.

It needs the caller's opt-in, both sandbox settings, the exact host, a port
from 1024 up, and a private IPv4 address. Each is tested to refuse alone.
"""

import contextlib
import http.client
import ipaddress
import logging
import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import pytest
import urllib3
from django.test import override_settings

from apps.outbound_http import client
from apps.outbound_http.addresses import is_sandbox_receiver_address
from apps.outbound_http.client import (
    DestinationRefused,
    FailureReason,
    OutboundRequestFailed,
    RefusalReason,
    request,
    resolve,
    validate_destination,
    validate_url,
)

from .conftest import FakeDNS, FakePoolFactory, FakeResponse, addrinfo

HOST = "host.docker.internal"
URL = f"http://{HOST}:9000/hooks/s3cr3t-path?token=t0ken-value"
GATEWAY = "172.17.0.1"
SECRETS = (HOST, "s3cr3t-path", "t0ken-value", GATEWAY, "127.0.0.1")

sandbox = override_settings(OPEN_SANDBOX=True, DEBUG=True)


@pytest.fixture
def in_a_sandbox() -> Iterator[None]:
    with sandbox:
        yield


def _refusal(call: Callable[[], object]) -> RefusalReason:
    with pytest.raises(DestinationRefused) as caught:
        call()
    return caught.value.reason


# The gate


@pytest.mark.parametrize("open_sandbox", [True, False])
@pytest.mark.parametrize("debug", [True, False])
@pytest.mark.parametrize("opt_in", [True, False])
def test_it_needs_the_opt_in_and_both_settings(
    open_sandbox: bool,
    debug: bool,
    opt_in: bool,
    dns: FakeDNS,
    pool: FakePoolFactory,
    plain_pool: FakePoolFactory,
) -> None:
    dns.answers[HOST] = addrinfo(GATEWAY, port=9000)
    calls: list[Callable[[], object]] = [
        lambda: validate_url(URL, allow_sandbox_receiver=opt_in),
        lambda: validate_destination(URL, allow_sandbox_receiver=opt_in),
        lambda: request("POST", URL, allow_sandbox_receiver=opt_in),
    ]

    with override_settings(OPEN_SANDBOX=open_sandbox, DEBUG=debug):
        if open_sandbox and debug and opt_in:
            for call in calls:
                call()
            assert len(plain_pool.calls) == 1
            return
        # The reason an http URL has always had, before any lookup.
        assert [_refusal(call) for call in calls] == [RefusalReason.SCHEME] * 3

    assert dns.calls == []
    assert pool.created == plain_pool.created == []


@pytest.mark.usefixtures("in_a_sandbox")
def test_a_caller_that_does_not_ask_never_gets_it(dns: FakeDNS) -> None:
    dns.answers[HOST] = addrinfo(GATEWAY, port=9000)

    assert _refusal(lambda: validate_url(URL)) is RefusalReason.SCHEME
    assert _refusal(lambda: validate_destination(URL)) is RefusalReason.SCHEME
    assert _refusal(lambda: request("POST", URL)) is RefusalReason.SCHEME
    assert dns.calls == []


@pytest.mark.parametrize("off", ["OPEN_SANDBOX", "DEBUG"])
def test_a_checked_url_is_refused_once_the_sandbox_is_off(
    off: str, dns: FakeDNS
) -> None:
    dns.answers[HOST] = addrinfo(GATEWAY, port=9000)
    with sandbox:
        destination = validate_url(URL, allow_sandbox_receiver=True)
        with override_settings(**{off: False}):
            assert _refusal(lambda: resolve(destination)) is RefusalReason.SCHEME
    assert dns.calls == []


# The URL


@pytest.mark.usefixtures("in_a_sandbox")
@pytest.mark.parametrize("port", [1024, 9000, 65535])
def test_the_url_is_taken_with_a_port_from_1024_up(port: int, dns: FakeDNS) -> None:
    destination = validate_url(
        f"http://{HOST}:{port}/a?b=c", allow_sandbox_receiver=True
    )

    assert (destination.host, destination.port) == (HOST, port)
    assert destination.target == "/a?b=c"
    assert destination.host_header == f"{HOST}:{port}"
    assert destination.ip_literal is None
    assert dns.calls == []


@pytest.mark.usefixtures("in_a_sandbox")
@pytest.mark.parametrize(
    ("url", "reason"),
    [
        (f"http://{HOST}/x", RefusalReason.PORT),
        (f"http://{HOST}:/x", RefusalReason.PORT),
        (f"http://{HOST}:0/x", RefusalReason.PORT),
        (f"http://{HOST}:80/x", RefusalReason.PORT),
        (f"http://{HOST}:443/x", RefusalReason.PORT),
        (f"http://{HOST}:1023/x", RefusalReason.PORT),
        (f"http://{HOST}:65536/x", RefusalReason.PORT),
        (f"http://{HOST}:abc/x", RefusalReason.PORT),
        (f"http://{HOST}:-9000/x", RefusalReason.PORT),
        # Only the exact name.
        (f"http://{HOST}.:9000/x", RefusalReason.SCHEME),
        (f"http://{HOST.upper()}:9000/x", RefusalReason.SCHEME),
        (f"http://a.{HOST}:9000/x", RefusalReason.SCHEME),
        (f"http://{HOST}.example.com:9000/x", RefusalReason.SCHEME),
        ("http://host。docker。internal:9000/x", RefusalReason.SCHEME),
        ("http://gateway.docker.internal:9000/x", RefusalReason.SCHEME),
        ("http://localhost:9000/x", RefusalReason.SCHEME),
        ("http://db:5432/x", RefusalReason.SCHEME),
        ("http://cache:6379/x", RefusalReason.SCHEME),
        ("http://hooks.example.com:9000/x", RefusalReason.SCHEME),
        ("http://127.0.0.1:9000/x", RefusalReason.SCHEME),
        (f"http://{GATEWAY}:9000/x", RefusalReason.SCHEME),
        ("http://192.168.65.254:9000/x", RefusalReason.SCHEME),
        ("http://169.254.169.254:9000/x", RefusalReason.SCHEME),
        ("http://2886795265:9000/x", RefusalReason.SCHEME),
        ("http://[::1]:9000/x", RefusalReason.SCHEME),
        # No user name or password, wherever it stands.
        (f"http://user@{HOST}:9000/x", RefusalReason.SCHEME),
        (f"http://user:made-up@{HOST}:9000/x", RefusalReason.SCHEME),
        (f"http://{HOST}:9000@evil.example.com:9000/x", RefusalReason.CREDENTIALS),
        # Every other rule stays.
        (f"http://{HOST}:9000\\@evil.example.com/x", RefusalReason.SYNTAX),
        (f"http://{HOST}:9000/a b", RefusalReason.SYNTAX),
        (f"http://{HOST}:9000/a\r\nX-Made-Up: 1", RefusalReason.SYNTAX),
        (f"http://{HOST}:9000/%zz", RefusalReason.SYNTAX),
        (f"http://{HOST}:9000/café", RefusalReason.SYNTAX),
        # Only http, and https keeps its own rules.
        (f"ftp://{HOST}:9000/x", RefusalReason.SCHEME),
        (f"//{HOST}:9000/x", RefusalReason.SCHEME),
        (f"https://{HOST}:9000/x", RefusalReason.PORT),
        (f"https://{GATEWAY}/x", RefusalReason.ADDRESS),
        ("https://169.254.169.254/latest/meta-data", RefusalReason.ADDRESS),
    ],
)
def test_refused_urls(
    url: str,
    reason: RefusalReason,
    dns: FakeDNS,
    pool: FakePoolFactory,
    plain_pool: FakePoolFactory,
) -> None:
    assert _refusal(lambda: validate_url(url, allow_sandbox_receiver=True)) is reason
    assert _refusal(lambda: request("POST", url, allow_sandbox_receiver=True)) is reason
    assert dns.calls == []
    assert pool.created == plain_pool.created == []


# The address


@pytest.mark.parametrize(
    "address",
    [
        "10.0.0.0",
        "10.255.255.255",
        "172.16.0.0",
        "172.31.255.255",
        GATEWAY,
        "192.168.0.0",
        "192.168.65.254",
        "192.168.255.255",
    ],
)
def test_private_ipv4_addresses_are_a_sandbox_receivers(address: str) -> None:
    assert is_sandbox_receiver_address(ipaddress.ip_address(address))


REFUSED_ADDRESSES = [
    "0.0.0.0",  # noqa: S104 - an address to refuse, not to listen on
    "127.0.0.1",
    "127.0.0.11",
    "169.254.169.254",
    "169.254.1.2",
    "100.100.100.200",
    "100.64.0.1",
    "9.255.255.255",
    "11.0.0.0",
    "172.15.255.255",
    "172.32.0.0",
    "192.167.255.255",
    "192.169.0.0",
    "198.18.0.1",
    "224.0.0.1",
    "255.255.255.255",
    "93.184.215.14",
    "::",
    "::1",
    "fd00:ec2::254",
    "fdc4:f303:9324::254",
    "fe80::1",
    "2606:4700::1",
    f"::ffff:{GATEWAY}",
    f"::{GATEWAY}",
    f"64:ff9b::{GATEWAY}",
]


@pytest.mark.parametrize("address", REFUSED_ADDRESSES)
def test_every_other_address_is_refused(address: str) -> None:
    assert not is_sandbox_receiver_address(ipaddress.ip_address(address))


@pytest.mark.usefixtures("in_a_sandbox")
@pytest.mark.parametrize(
    "answer",
    [
        *((address,) for address in REFUSED_ADDRESSES),
        (GATEWAY, "169.254.169.254"),
        ("93.184.215.14", GATEWAY),
        (GATEWAY, "fd00::1"),
    ],
)
def test_a_name_that_leads_elsewhere_is_refused_at_both_checks(
    answer: tuple[str, ...], dns: FakeDNS, plain_pool: FakePoolFactory
) -> None:
    dns.answers[HOST] = addrinfo(*answer, port=9000)

    for call in (
        lambda: validate_destination(URL, allow_sandbox_receiver=True),
        lambda: request("POST", URL, allow_sandbox_receiver=True),
    ):
        assert _refusal(call) is RefusalReason.ADDRESS
    assert plain_pool.created == []


@pytest.mark.usefixtures("in_a_sandbox")
def test_a_name_that_changes_after_registration_is_refused_at_the_send(
    dns: FakeDNS, plain_pool: FakePoolFactory
) -> None:
    dns.answers[HOST] = addrinfo(GATEWAY, port=9000)
    validate_destination(URL, allow_sandbox_receiver=True)

    dns.answers[HOST] = addrinfo("169.254.169.254", port=9000)

    assert (
        _refusal(lambda: request("POST", URL, allow_sandbox_receiver=True))
        is RefusalReason.ADDRESS
    )
    assert plain_pool.created == []


@pytest.mark.usefixtures("in_a_sandbox")
def test_only_ipv4_is_asked_for_and_only_for_the_receiver(dns: FakeDNS) -> None:
    dns.answers[HOST] = addrinfo(GATEWAY, port=9000)
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14")

    validate_destination(URL, allow_sandbox_receiver=True)
    validate_destination("https://hooks.example.com/", allow_sandbox_receiver=True)

    assert dns.families == [socket.AF_INET, 0]


@pytest.mark.usefixtures("in_a_sandbox")
def test_the_opt_in_changes_no_other_host(dns: FakeDNS) -> None:
    dns.answers[HOST] = addrinfo(GATEWAY)
    dns.answers["private.example.com"] = addrinfo("192.168.65.254")

    for url in (f"https://{HOST}/x", "https://private.example.com/x"):
        assert (
            _refusal(
                lambda url=url: validate_destination(url, allow_sandbox_receiver=True)  # type: ignore[misc]
            )
            is RefusalReason.ADDRESS
        )


# The request


@pytest.mark.usefixtures("in_a_sandbox")
def test_the_request_goes_to_the_checked_address_over_plain_http(
    dns: FakeDNS, pool: FakePoolFactory, plain_pool: FakePoolFactory
) -> None:
    dns.answers[HOST] = addrinfo(GATEWAY, port=9000)
    plain_pool.response = FakeResponse(status=302, headers={"Location": "http://db/"})

    response = request(
        "POST",
        URL,
        headers={"X-Sig": "abc"},
        body=b"{}",
        read_body=False,
        allow_sandbox_receiver=True,
    )

    # Never followed.
    assert response.status == 302
    assert dns.calls == [HOST]
    assert pool.created == []
    [created] = plain_pool.created
    assert (created["host"], created["port"]) == (GATEWAY, 9000)
    assert created["retries"] is False
    [call] = plain_pool.calls
    assert call.url == "/hooks/s3cr3t-path?token=t0ken-value"
    assert call.headers["Host"] == f"{HOST}:9000"
    assert call.headers["Accept-Encoding"] == "identity"
    assert call.kwargs["redirect"] is False
    assert call.kwargs["retries"] is False
    assert plain_pool.closed == 1


# Real urllib3 over a loopback server


@dataclass
class Server:
    """A plain http server on 127.0.0.1 that keeps the one request it got."""

    port: int
    received: list[bytes] = field(default_factory=list)


@contextlib.contextmanager
def _serve(script: Callable[[socket.socket], None]) -> Iterator[Server]:
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(5)
    server = Server(listener.getsockname()[1])

    def run() -> None:
        with contextlib.suppress(OSError):
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(5)
                server.received.append(_read_request(conn))
                script(conn)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        thread.join(timeout=5)
        listener.close()


def _read_request(conn: socket.socket) -> bytes:
    data = b""
    while not data.endswith(b"\r\n\r\n{}"):
        chunk = conn.recv(4096)
        if not chunk:
            break
        data += chunk
    return data


def _no_content(conn: socket.socket) -> None:
    conn.sendall(b"HTTP/1.1 204 No Content\r\n\r\n")


def _drip_headers(conn: socket.socket) -> None:
    conn.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
    for _ in range(40):
        conn.sendall(b"y")
        time.sleep(0.05)


@pytest.fixture
def loopback(
    monkeypatch: pytest.MonkeyPatch, dns: FakeDNS
) -> Iterator[Callable[[int], str]]:
    """Real urllib3, with only the lookup and the address rule replaced."""
    monkeypatch.setattr(
        urllib3, "HTTPConnectionPool", urllib3.connectionpool.HTTPConnectionPool
    )
    monkeypatch.setattr(client, "is_sandbox_receiver_address", lambda address: True)

    def aim(port: int) -> str:
        # urllib3 looks the checked address up too.
        for name in (HOST, "127.0.0.1"):
            dns.answers[name] = addrinfo("127.0.0.1", port=port)
        return f"http://{HOST}:{port}/hooks/s3cr3t-path?token=t0ken-value"

    with sandbox:
        yield aim


def test_the_request_arrives_whole_and_nothing_names_it_in_the_logs(
    loopback: Callable[[int], str],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level(logging.DEBUG)
    # No proxy is used, whatever the environment says.
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")

    with _serve(_no_content) as server:
        url = loopback(server.port)
        response = request(
            "POST",
            url,
            headers={"webhook-id": "made-up"},
            body=b"{}",
            read_body=False,
            allow_sandbox_receiver=True,
        )

    assert response.status == http.client.NO_CONTENT
    [received] = server.received
    head, _, body = received.partition(b"\r\n\r\n")
    lines = head.decode("ascii").split("\r\n")
    assert lines[0] == "POST /hooks/s3cr3t-path?token=t0ken-value HTTP/1.1"
    assert f"Host: {HOST}:{server.port}" in lines
    assert "webhook-id: made-up" in lines
    assert body == b"{}"
    for record in caplog.records:
        text = record.getMessage() + repr(record.args)
        assert not [secret for secret in SECRETS if secret in text]


def test_a_slow_receiver_hits_the_total_deadline(
    loopback: Callable[[int], str],
) -> None:
    with (
        _serve(_drip_headers) as server,
        override_settings(
            OUTBOUND_HTTP_READ_TIMEOUT_SECONDS=1,
            OUTBOUND_HTTP_TOTAL_TIMEOUT_SECONDS=0.5,
        ),
    ):
        url = loopback(server.port)
        started = time.monotonic()
        with pytest.raises(OutboundRequestFailed) as caught:
            request("POST", url, body=b"{}", allow_sandbox_receiver=True)
        elapsed = time.monotonic() - started

    assert caught.value.reason is FailureReason.TIMEOUT
    assert elapsed < 1.5


def test_nobody_listening_is_a_connection_failure(
    loopback: Callable[[int], str],
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]

    with pytest.raises(OutboundRequestFailed) as caught:
        request("POST", loopback(port), body=b"{}", allow_sandbox_receiver=True)

    assert caught.value.reason is FailureReason.CONNECTION
