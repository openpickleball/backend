"""Requests: resolve once, check every address, connect to the checked one."""

import ipaddress
import logging
import socket

import certifi
import pytest
import urllib3
from django.test import override_settings
from urllib3.exceptions import (
    NewConnectionError,
    ProtocolError,
    ReadTimeoutError,
    SSLError,
)

from apps.outbound_http.client import (
    DestinationRefused,
    FailureReason,
    OutboundHTTPError,
    OutboundRequestFailed,
    RefusalReason,
    ResponseTooLarge,
    request,
    resolve,
    validate_destination,
    validate_url,
)

from .conftest import FakeDNS, FakePoolFactory, FakeResponse, addrinfo

HOOK = "https://hooks.example.com/deliver/s3cr3t-path?token=t0ken-value"
SECRETS = ("hooks.example.com", "s3cr3t-path", "t0ken-value", "93.184.215.14")


def test_resolves_once_and_connects_to_the_checked_address(
    dns: FakeDNS, pool: FakePoolFactory
) -> None:
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14")
    pool.response = FakeResponse(status=200, headers={"x-a": "b"}, body=b"ok")

    response = request("POST", HOOK, headers={"X-Sig": "abc"}, body=b"{}")

    assert dns.calls == ["hooks.example.com"]
    assert len(pool.created) == 1
    created = pool.created[0]
    assert created["host"] == "93.184.215.14"
    assert created["port"] == 443
    assert created["server_hostname"] == "hooks.example.com"
    assert created["assert_hostname"] == "hooks.example.com"
    assert created["cert_reqs"] == "CERT_REQUIRED"
    assert created["ca_certs"] == certifi.where()
    assert created["retries"] is False
    assert created["maxsize"] == 1
    assert created["block"] is True

    assert len(pool.calls) == 1
    call = pool.calls[0]
    assert call.method == "POST"
    assert call.url == "/deliver/s3cr3t-path?token=t0ken-value"
    assert call.body == b"{}"
    assert call.headers["Host"] == "hooks.example.com"
    assert call.headers["X-Sig"] == "abc"
    assert call.headers["Accept-Encoding"] == "identity"
    assert call.kwargs["redirect"] is False
    assert call.kwargs["retries"] is False
    assert call.kwargs["preload_content"] is False
    assert call.kwargs["decode_content"] is False

    assert response.status == 200
    assert response.headers == {"x-a": "b"}
    assert response.body == b"ok"
    assert pool.response.released is True
    assert pool.closed == 1


def test_a_new_pool_for_every_request(dns: FakeDNS, pool: FakePoolFactory) -> None:
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14")
    request("GET", HOOK)
    pool.response = FakeResponse()
    request("GET", HOOK)
    assert len(pool.created) == 2
    assert pool.closed == 2
    assert dns.calls == ["hooks.example.com", "hooks.example.com"]


def test_public_at_registration_private_at_delivery_is_not_contacted(
    dns: FakeDNS, pool: FakePoolFactory
) -> None:
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14")
    validate_destination(HOOK)

    dns.answers["hooks.example.com"] = addrinfo("10.0.0.5")
    with pytest.raises(DestinationRefused) as caught:
        request("POST", HOOK, body=b"{}")

    assert caught.value.reason is RefusalReason.ADDRESS
    assert pool.created == []


@pytest.mark.parametrize(
    "answer",
    [
        ("127.0.0.1",),
        ("::1",),
        ("169.254.169.254",),
        ("::ffff:10.0.0.1",),
        ("::ffff:169.254.169.254",),
        ("fe80::1",),
        ("100.64.0.1",),
        ("93.184.215.14", "10.0.0.1"),
        ("2606:4700::1", "fd00::1"),
        ("10.0.0.1", "93.184.215.14"),
    ],
)
def test_refused_dns_answers(
    answer: tuple[str, ...], dns: FakeDNS, pool: FakePoolFactory
) -> None:
    dns.answers["hooks.example.com"] = addrinfo(*answer)
    with pytest.raises(DestinationRefused) as caught:
        request("GET", HOOK)
    assert caught.value.reason is RefusalReason.ADDRESS
    assert pool.created == []


def test_registration_check_refuses_a_private_answer(dns: FakeDNS) -> None:
    dns.answers["hooks.example.com"] = addrinfo("192.168.0.10")
    with pytest.raises(DestinationRefused) as caught:
        validate_destination(HOOK)
    assert caught.value.reason is RefusalReason.ADDRESS


def test_localhost_is_refused(dns: FakeDNS, pool: FakePoolFactory) -> None:
    dns.answers["localhost"] = addrinfo("127.0.0.1", "::1")
    with pytest.raises(DestinationRefused) as caught:
        request("GET", "https://localhost/")
    assert caught.value.reason is RefusalReason.ADDRESS
    assert pool.created == []


def test_an_unusual_literal_never_reaches_dns(
    dns: FakeDNS, pool: FakePoolFactory
) -> None:
    with pytest.raises(DestinationRefused) as caught:
        request("GET", "https://2130706433/")
    assert caught.value.reason is RefusalReason.IP_LITERAL_FORM
    assert dns.calls == []
    assert pool.created == []


def test_name_not_found(dns: FakeDNS, pool: FakePoolFactory) -> None:
    with pytest.raises(DestinationRefused) as caught:
        request("GET", HOOK)
    assert caught.value.reason is RefusalReason.DNS
    assert pool.created == []


def test_empty_dns_answer(dns: FakeDNS, pool: FakePoolFactory) -> None:
    dns.answers["hooks.example.com"] = []
    with pytest.raises(DestinationRefused) as caught:
        request("GET", HOOK)
    assert caught.value.reason is RefusalReason.DNS
    assert pool.created == []


def test_dns_os_error(dns: FakeDNS, pool: FakePoolFactory) -> None:
    dns.error = OSError("resolver broke")
    with pytest.raises(DestinationRefused) as caught:
        request("GET", HOOK)
    assert caught.value.reason is RefusalReason.DNS


def test_unparseable_dns_address_is_refused(
    dns: FakeDNS, pool: FakePoolFactory
) -> None:
    dns.answers["hooks.example.com"] = addrinfo("not-an-address")
    with pytest.raises(DestinationRefused) as caught:
        request("GET", HOOK)
    assert caught.value.reason is RefusalReason.ADDRESS
    assert pool.created == []


def test_resolve_drops_duplicates_and_keeps_order(dns: FakeDNS) -> None:
    dns.answers["hooks.example.com"] = addrinfo(
        "93.184.215.14", "2606:4700::1", "93.184.215.14"
    )
    addresses = resolve(validate_url(HOOK))
    assert addresses == (
        ipaddress.ip_address("93.184.215.14"),
        ipaddress.ip_address("2606:4700::1"),
    )


def test_connects_to_an_ipv6_answer(dns: FakeDNS, pool: FakePoolFactory) -> None:
    dns.answers["hooks.example.com"] = addrinfo("2606:4700::1")
    request("GET", HOOK)
    assert pool.created[0]["host"] == "2606:4700::1"
    assert pool.created[0]["server_hostname"] == "hooks.example.com"


def test_public_ip_literal_skips_dns(dns: FakeDNS, pool: FakePoolFactory) -> None:
    request("GET", "https://[2606:4700:4700::1111]/x")
    assert dns.calls == []
    created = pool.created[0]
    assert created["host"] == "2606:4700:4700::1111"
    assert created["server_hostname"] is None
    assert created["assert_hostname"] == "2606:4700:4700::1111"
    assert pool.calls[0].headers["Host"] == "[2606:4700:4700::1111]"


def test_redirect_is_returned_not_followed(dns: FakeDNS, pool: FakePoolFactory) -> None:
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14")
    pool.response = FakeResponse(
        status=302, headers={"location": "https://169.254.169.254/"}
    )

    response = request("POST", HOOK, body=b"{}")

    assert response.status == 302
    assert response.headers["location"] == "https://169.254.169.254/"
    assert len(pool.calls) == 1
    assert pool.calls[0].kwargs["redirect"] is False
    assert dns.calls == ["hooks.example.com"]


@override_settings(
    OUTBOUND_HTTP_CONNECT_TIMEOUT_SECONDS=2,
    OUTBOUND_HTTP_READ_TIMEOUT_SECONDS=7,
)
def test_timeouts_come_from_settings(dns: FakeDNS, pool: FakePoolFactory) -> None:
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14")
    request("GET", HOOK)
    timeout = pool.created[0]["timeout"]
    assert isinstance(timeout, urllib3.Timeout)
    assert timeout.connect_timeout == 2
    assert timeout.read_timeout == 7


def test_default_settings() -> None:
    from django.conf import settings

    assert settings.OUTBOUND_HTTP_CONNECT_TIMEOUT_SECONDS == 3
    assert settings.OUTBOUND_HTTP_READ_TIMEOUT_SECONDS == 5
    assert settings.OUTBOUND_HTTP_ALLOWED_PORTS == ()
    assert settings.OUTBOUND_HTTP_MAX_RESPONSE_BYTES == 1024 * 1024


@override_settings(OUTBOUND_HTTP_ALLOWED_PORTS=(8443,))
def test_allowed_port_is_used_for_the_connection(
    dns: FakeDNS, pool: FakePoolFactory
) -> None:
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14", port=8443)
    request("GET", "https://hooks.example.com:8443/x")
    assert pool.created[0]["port"] == 8443
    assert pool.calls[0].headers["Host"] == "hooks.example.com:8443"


@override_settings(OUTBOUND_HTTP_MAX_RESPONSE_BYTES=10)
def test_oversized_body_raises(dns: FakeDNS, pool: FakePoolFactory) -> None:
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14")
    pool.response = FakeResponse(body=b"x" * 11)
    with pytest.raises(ResponseTooLarge):
        request("GET", HOOK)
    assert pool.closed == 1
    assert pool.response.released is True


@override_settings(OUTBOUND_HTTP_MAX_RESPONSE_BYTES=10)
def test_body_at_the_limit_is_returned(dns: FakeDNS, pool: FakePoolFactory) -> None:
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14")
    pool.response = FakeResponse(body=b"x" * 10)
    assert request("GET", HOOK).body == b"x" * 10


@override_settings(OUTBOUND_HTTP_MAX_RESPONSE_BYTES=10)
def test_oversized_content_length_raises_before_reading(
    dns: FakeDNS, pool: FakePoolFactory
) -> None:
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14")
    pool.response = FakeResponse(headers={"content-length": "11"}, body=b"")
    with pytest.raises(ResponseTooLarge):
        request("GET", HOOK)
    assert pool.closed == 1


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (
            ReadTimeoutError(None, "/deliver/s3cr3t-path", "timed out"),  # type: ignore[arg-type]  # urllib3 allows a missing pool
            FailureReason.TIMEOUT,
        ),
        (
            SSLError("certificate verify failed for hooks.example.com"),
            FailureReason.TLS,
        ),
        (
            NewConnectionError(None, "connect to 93.184.215.14 failed"),  # type: ignore[arg-type]  # urllib3 allows a missing connection
            FailureReason.CONNECTION,
        ),
        (ProtocolError("hooks.example.com reset"), FailureReason.PROTOCOL),
        # What urllib3 raises with retries off when the peer resets or
        # closes the connection: a ProtocolError wrapping the OSError.
        (
            ProtocolError(
                "Connection aborted.", ConnectionResetError("reset by 93.184.215.14")
            ),
            FailureReason.CONNECTION,
        ),
        (
            ProtocolError("Connection aborted.", BrokenPipeError("hooks.example.com")),
            FailureReason.CONNECTION,
        ),
        (
            ProtocolError("Connection aborted.", OSError("hooks.example.com")),
            FailureReason.CONNECTION,
        ),
        (ConnectionResetError("reset by 93.184.215.14"), FailureReason.CONNECTION),
        (TimeoutError("hooks.example.com"), FailureReason.TIMEOUT),
        (OSError("hooks.example.com"), FailureReason.CONNECTION),
    ],
)
def test_transport_errors_are_wrapped_without_the_url(
    error: Exception,
    reason: FailureReason,
    dns: FakeDNS,
    pool: FakePoolFactory,
) -> None:
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14")
    pool.error = error
    with pytest.raises(OutboundRequestFailed) as caught:
        request("POST", HOOK)
    assert caught.value.reason is reason
    assert isinstance(caught.value, OutboundHTTPError)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__ is True
    for secret in SECRETS:
        assert secret not in str(caught.value)
    assert pool.closed == 1


def test_logs_hold_no_url_or_address(
    dns: FakeDNS, pool: FakePoolFactory, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="apps.outbound_http")
    dns.answers["hooks.example.com"] = addrinfo("10.0.0.5")
    with pytest.raises(DestinationRefused):
        request("GET", HOOK)
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14")
    pool.error = SSLError("bad cert for hooks.example.com")
    with pytest.raises(OutboundRequestFailed):
        request("GET", HOOK)
    assert caplog.records
    for secret in (*SECRETS, "10.0.0.5"):
        assert secret not in caplog.text


@pytest.mark.parametrize("method", ["get", "CONNECT", "TRACE", "GET /x", ""])
def test_unknown_methods_are_refused(method: str, pool: FakePoolFactory) -> None:
    with pytest.raises(ValueError, match="method"):
        request(method, HOOK)
    assert pool.created == []


@pytest.mark.parametrize("name", ["Host", "host", "HOST"])
def test_a_caller_cannot_set_the_host_header(name: str, pool: FakePoolFactory) -> None:
    with pytest.raises(ValueError, match="Host"):
        request("GET", HOOK, headers={name: "169.254.169.254"})
    assert pool.created == []


def test_getaddrinfo_is_asked_for_tcp_on_the_port(
    dns: FakeDNS, pool: FakePoolFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[object, ...]] = []

    def spy(
        host: str,
        port: object,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> object:
        seen.append((host, port, family, type, proto))
        return addrinfo("93.184.215.14")

    monkeypatch.setattr(socket, "getaddrinfo", spy)
    request("GET", HOOK)
    assert seen == [
        ("hooks.example.com", 443, 0, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    ]


def test_the_real_pool_takes_the_arguments_without_connecting(
    dns: FakeDNS, pool: FakePoolFactory
) -> None:
    """The recorded arguments build urllib3's own pool and connection.

    Building them opens no socket; this checks that urllib3 puts the
    checked address, SNI name, and certificate name where expected.
    """
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14")
    request("GET", HOOK)
    kwargs = dict(pool.created[0])
    real = urllib3.connectionpool.HTTPSConnectionPool(**kwargs)  # type: ignore[arg-type]  # recorded as objects
    try:
        connection = real._new_conn()
        assert isinstance(connection, urllib3.connection.HTTPSConnection)
        assert connection.host == "93.184.215.14"
        assert connection.port == 443
        assert connection.server_hostname == "hooks.example.com"
        assert connection.assert_hostname == "hooks.example.com"
        assert connection.ca_certs == certifi.where()
        assert connection.sock is None
        assert real.proxy is None
    finally:
        real.close()


def test_an_error_while_reading_the_body_is_wrapped(
    dns: FakeDNS, pool: FakePoolFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    dns.answers["hooks.example.com"] = addrinfo("93.184.215.14")

    def broken_read(
        amt: int | None = None, decode_content: bool | None = None
    ) -> bytes:
        raise ProtocolError("connection to hooks.example.com broken")

    monkeypatch.setattr(pool.response, "read", broken_read)
    with pytest.raises(OutboundRequestFailed) as caught:
        request("GET", HOOK)
    assert caught.value.reason is FailureReason.PROTOCOL
    assert pool.response.released is True
    assert pool.closed == 1
