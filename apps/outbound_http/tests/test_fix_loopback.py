"""Real urllib3 over a loopback TLS server: log leaks and the total deadline.

These tests run urllib3's own connection code against a server on
127.0.0.1 that this test starts, with a certificate made here. Only the
address rule (127.0.0.1 is refused otherwise), name resolution, and the
trusted CA file are replaced. Nothing leaves the machine.
"""

import contextlib
import datetime
import logging
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import certifi
import pytest
import urllib3
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from django.test import override_settings

from apps.outbound_http import client
from apps.outbound_http.client import (
    FailureReason,
    OutboundHTTPError,
    OutboundRequestFailed,
    request,
)

from .conftest import FakeDNS, addrinfo

HOST = "hooks.example.com"
PATH = "/deliver/s3cr3t-path"
QUERY = "token=t0ken-value"
SECRETS = (HOST, "s3cr3t-path", "t0ken-value", "127.0.0.1")

type Script = Callable[[ssl.SSLSocket], None]


@dataclass(frozen=True)
class Certs:
    ca: Path
    good_chain: Path
    good_key: Path
    wrong_chain: Path
    wrong_key: Path


def _name(common: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])


def _write_leaf(
    directory: Path,
    stem: str,
    dns_name: str,
    ca_key: ec.EllipticCurvePrivateKey,
    ca_cert: x509.Certificate,
) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name(dns_name))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(dns_name)]), False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    chain = directory / f"{stem}.pem"
    chain.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path = directory / f"{stem}.key"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return chain, key_path


@pytest.fixture(scope="module")
def certs(tmp_path_factory: pytest.TempPathFactory) -> Certs:
    directory = tmp_path_factory.mktemp("outbound-certs")
    ca_key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.UTC)
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(_name("Made-up Test CA"))
        .issuer_name(_name("Made-up Test CA"))
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False
        )
        .sign(ca_key, hashes.SHA256())
    )
    ca = directory / "ca.pem"
    ca.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    good_chain, good_key = _write_leaf(directory, "good", HOST, ca_key, ca_cert)
    wrong_chain, wrong_key = _write_leaf(
        directory, "wrong", "other.example", ca_key, ca_cert
    )
    return Certs(ca, good_chain, good_key, wrong_chain, wrong_key)


def _read_request_head(conn: ssl.SSLSocket) -> None:
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(4096)
        if not chunk:
            return
        data += chunk


@dataclass
class Server:
    port: int
    thread: threading.Thread
    listener: socket.socket


@contextlib.contextmanager
def _serve(
    certs: Certs, script: Script, *, wrong_cert: bool = False
) -> Iterator[Server]:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    if wrong_cert:
        context.load_cert_chain(certs.wrong_chain, certs.wrong_key)
    else:
        context.load_cert_chain(certs.good_chain, certs.good_key)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(5)
    port = listener.getsockname()[1]

    def run() -> None:
        try:
            raw, _ = listener.accept()
        except OSError:
            return
        try:
            with context.wrap_socket(raw, server_side=True) as conn:
                script(conn)
        except (OSError, ssl.SSLError):
            pass
        finally:
            raw.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield Server(port, thread, listener)
    finally:
        listener.close()
        thread.join(timeout=5)


@pytest.fixture
def loopback(
    monkeypatch: pytest.MonkeyPatch, dns: FakeDNS, certs: Certs
) -> Callable[[int], None]:
    """Point the client at the loopback server on a port, with real urllib3."""
    monkeypatch.setattr(
        urllib3, "HTTPSConnectionPool", urllib3.connectionpool.HTTPSConnectionPool
    )
    monkeypatch.setattr(client, "is_allowed_address", lambda address: True)
    monkeypatch.setattr(certifi, "where", lambda: str(certs.ca))

    def aim(port: int) -> None:
        dns.answers[HOST] = addrinfo("127.0.0.1", port=port)
        dns.answers["127.0.0.1"] = addrinfo("127.0.0.1", port=port)

    return aim


def _url(port: int) -> str:
    return f"https://{HOST}:{port}{PATH}?{QUERY}"


def _assert_no_secrets(caplog: pytest.LogCaptureFixture) -> None:
    for secret in SECRETS:
        assert secret not in caplog.text
    for record in caplog.records:
        text = record.getMessage() + repr(record.args)
        for secret in SECRETS:
            assert secret not in text


def _ok(conn: ssl.SSLSocket) -> None:
    _read_request_head(conn)
    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")


def _broken_header(conn: ssl.SSLSocket) -> None:
    _read_request_head(conn)
    conn.sendall(
        b"HTTP/1.1 200 OK\r\nBroken header line\r\nContent-Length: 2\r\n\r\nok"
    )
    time.sleep(0.2)


def test_a_plain_request_works_over_real_urllib3(
    loopback: Callable[[int], None], certs: Certs
) -> None:
    with _serve(certs, _ok) as server:
        loopback(server.port)
        with override_settings(OUTBOUND_HTTP_ALLOWED_PORTS=(server.port,)):
            response = request("GET", _url(server.port))
        assert response.status == 200
        assert response.body == b"ok"


def test_debug_logs_hold_no_target_host_or_address(
    loopback: Callable[[int], None],
    certs: Certs,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    with _serve(certs, _ok) as server:
        loopback(server.port)
        with override_settings(OUTBOUND_HTTP_ALLOWED_PORTS=(server.port,)):
            request("GET", _url(server.port))
    _assert_no_secrets(caplog)


def test_a_malformed_header_logs_no_url(
    loopback: Callable[[int], None],
    certs: Certs,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    with _serve(certs, _broken_header) as server:
        loopback(server.port)
        # The response may or may not parse; either way no URL is logged.
        with (
            override_settings(OUTBOUND_HTTP_ALLOWED_PORTS=(server.port,)),
            contextlib.suppress(OutboundHTTPError),
        ):
            request("GET", _url(server.port))
    _assert_no_secrets(caplog)


def test_a_hostname_mismatch_logs_no_host_or_certificate(
    loopback: Callable[[int], None],
    certs: Certs,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    with _serve(certs, _ok, wrong_cert=True) as server:
        loopback(server.port)
        with (
            override_settings(OUTBOUND_HTTP_ALLOWED_PORTS=(server.port,)),
            pytest.raises(OutboundRequestFailed) as caught,
        ):
            request("GET", _url(server.port))
    assert caught.value.reason is FailureReason.TLS
    _assert_no_secrets(caplog)
    assert "other.example" not in caplog.text


def _drip_body(conn: ssl.SSLSocket) -> None:
    _read_request_head(conn)
    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n")
    for _ in range(40):
        conn.sendall(b"x")
        time.sleep(0.05)


def _drip_headers(conn: ssl.SSLSocket) -> None:
    _read_request_head(conn)
    conn.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
    for _ in range(40):
        conn.sendall(b"y")
        time.sleep(0.05)


def _endless_continue(conn: ssl.SSLSocket) -> None:
    _read_request_head(conn)
    for _ in range(200):
        conn.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
        time.sleep(0.01)


@pytest.mark.parametrize("script", [_drip_body, _drip_headers, _endless_continue])
def test_a_slow_server_hits_the_total_deadline(
    script: Script,
    loopback: Callable[[int], None],
    certs: Certs,
) -> None:
    with _serve(certs, script) as server:
        loopback(server.port)
        started = time.monotonic()
        with (
            override_settings(
                OUTBOUND_HTTP_ALLOWED_PORTS=(server.port,),
                OUTBOUND_HTTP_CONNECT_TIMEOUT_SECONDS=1,
                OUTBOUND_HTTP_READ_TIMEOUT_SECONDS=1,
                OUTBOUND_HTTP_TOTAL_TIMEOUT_SECONDS=0.5,
            ),
            pytest.raises(OutboundRequestFailed) as caught,
        ):
            request("GET", _url(server.port))
        elapsed = time.monotonic() - started
    assert caught.value.reason is FailureReason.TIMEOUT
    assert elapsed < 1.5


def test_the_total_timeout_default() -> None:
    from django.conf import settings

    assert settings.OUTBOUND_HTTP_TOTAL_TIMEOUT_SECONDS == 15
