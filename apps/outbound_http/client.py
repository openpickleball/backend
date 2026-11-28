"""The one client for outbound HTTP requests to URLs others give OPEN (#120).

Webhook URLs come from partners and evidence URLs from organizers, so a
request to one must never reach a private network or a cloud metadata
service. The rules (ADR 0065):

- ``https`` only, no user info, port 443 unless
  ``OUTBOUND_HTTP_ALLOWED_PORTS`` lists another.
- A host is a DNS name or a canonical IP literal. A numeric host in any
  other form (decimal, octal, hex, short dotted) and an IPv6 zone id are
  refused before any name is resolved.
- Every address the name resolves to must pass ``is_allowed_address``.
  The name is resolved once per request and the connection goes to the
  checked address, with the name kept for SNI, the certificate check,
  and the Host header, so a changed DNS answer cannot redirect it.
- No redirects are followed, nothing is retried, timeouts and the body
  limit come from settings, and no proxy is used.
- Errors and log lines carry a fixed reason code, never the URL or an
  address: webhook URLs often hold secrets.
"""

import http.client
import logging
import socket
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from ipaddress import IPv4Address, IPv6Address
from urllib.parse import urlsplit

import certifi
import urllib3
from django.conf import settings
from urllib3.exceptions import (
    HTTPError as Urllib3HTTPError,
)
from urllib3.exceptions import (
    NewConnectionError,
    ProtocolError,
    SSLError,
)
from urllib3.exceptions import (
    TimeoutError as Urllib3TimeoutError,
)

from .addresses import IPAddress, is_allowed_address

logger = logging.getLogger(__name__)

HTTPS_PORT = 443
ALLOWED_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"})
_LABEL_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")
_MAX_HOST_LENGTH = 253
_MAX_LABEL_LENGTH = 63
_READ_CHUNK_BYTES = 64 * 1024


class RefusalReason(StrEnum):
    SYNTAX = "syntax"
    SCHEME = "scheme"
    CREDENTIALS = "credentials"
    PORT = "port"
    HOST = "host"
    IP_LITERAL_FORM = "ip_literal_form"
    ADDRESS = "address"
    DNS = "dns"


class FailureReason(StrEnum):
    TIMEOUT = "timeout"
    TLS = "tls"
    CONNECTION = "connection"
    PROTOCOL = "protocol"


class OutboundHTTPError(Exception):
    """Base class for every error the outbound client raises."""


class DestinationRefused(OutboundHTTPError):
    """The URL or an address it resolves to is not allowed. Nothing was sent."""

    def __init__(self, reason: RefusalReason) -> None:
        self.reason = reason
        super().__init__(f"Outbound request refused: {reason}.")


class OutboundRequestFailed(OutboundHTTPError):
    """The request was allowed but did not complete."""

    def __init__(self, reason: FailureReason) -> None:
        self.reason = reason
        super().__init__(f"Outbound request failed: {reason}.")


class ResponseTooLarge(OutboundHTTPError):
    """The response body is larger than OUTBOUND_HTTP_MAX_RESPONSE_BYTES."""

    def __init__(self) -> None:
        super().__init__("Outbound response body too large.")


@dataclass(frozen=True, slots=True)
class Destination:
    """A checked URL. ``target`` is the path and query; the fragment is dropped."""

    host: str
    port: int
    target: str
    ip_literal: IPAddress | None

    @property
    def host_header(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return host if self.port == HTTPS_PORT else f"{host}:{self.port}"


@dataclass(frozen=True, slots=True)
class OutboundResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes


def _refuse(reason: RefusalReason) -> DestinationRefused:
    logger.warning("Outbound request refused: %s.", reason)
    return DestinationRefused(reason)


def _has_bad_character(url: str) -> bool:
    # urlsplit silently drops tabs and newlines, and a backslash is a
    # path separator to some parsers, so refuse them outright.
    return any(ord(c) <= 0x20 or ord(c) == 0x7F or c == "\\" for c in url)


def _looks_numeric(host: str) -> bool:
    # A trailing dot still names the same host, so look at the label before it.
    last = host.removesuffix(".").rsplit(".", 1)[-1]
    return last.isdigit() or last.startswith("0x")


def _check_labels(host: str) -> str:
    if len(host) > _MAX_HOST_LENGTH:
        raise _refuse(RefusalReason.HOST)
    for label in host.split("."):
        if (
            not label
            or len(label) > _MAX_LABEL_LENGTH
            or label.startswith("-")
            or label.endswith("-")
            or not set(label) <= _LABEL_CHARACTERS
        ):
            raise _refuse(RefusalReason.HOST)
    return host


def _check_ip_literal(literal: IPAddress) -> tuple[str, IPAddress]:
    if not is_allowed_address(literal):
        raise _refuse(RefusalReason.ADDRESS)
    return str(literal), literal


def _check_bracketed(netloc_host: str) -> tuple[str, IPAddress]:
    inner = netloc_host[1:-1]
    if "%" in inner or inner[:1].lower() == "v":
        raise _refuse(RefusalReason.IP_LITERAL_FORM)
    try:
        literal = IPv6Address(inner)
    except ValueError:
        raise _refuse(RefusalReason.IP_LITERAL_FORM) from None
    return _check_ip_literal(literal)


def _check_host(netloc_host: str) -> tuple[str, IPAddress | None]:
    """Check the host part of the authority; return the host and any IP literal."""
    if netloc_host.startswith("["):
        return _check_bracketed(netloc_host)
    if not netloc_host:
        raise _refuse(RefusalReason.HOST)
    if not netloc_host.isascii():
        # IDNA maps look-alikes such as full-width digits and dots to ASCII,
        # so a non-ASCII host can spell an IP address. Check what it maps to.
        try:
            encoded = netloc_host.encode("idna").decode("ascii").lower()
        except UnicodeError:
            raise _refuse(RefusalReason.HOST) from None
        if _looks_numeric(encoded):
            raise _refuse(RefusalReason.IP_LITERAL_FORM)
        return _check_labels(encoded), None
    host = netloc_host.lower()
    if _looks_numeric(host):
        # Only a canonical dotted quad passes; Python 3.13 refuses leading
        # zeros, and short, decimal, octal, and hex forms never parse.
        try:
            literal = IPv4Address(host)
        except ValueError:
            raise _refuse(RefusalReason.IP_LITERAL_FORM) from None
        if str(literal) != host:
            raise _refuse(RefusalReason.IP_LITERAL_FORM)
        return _check_ip_literal(literal)
    return _check_labels(host), None


def _allowed_ports() -> frozenset[int]:
    return frozenset({HTTPS_PORT, *settings.OUTBOUND_HTTP_ALLOWED_PORTS})


def validate_url(url: str) -> Destination:
    """Check a URL's syntax and any IP literal in it. Resolves no names."""
    if not isinstance(url, str) or _has_bad_character(url):
        raise _refuse(RefusalReason.SYNTAX)
    try:
        parts = urlsplit(url)
    except ValueError:
        raise _refuse(RefusalReason.SYNTAX) from None
    if not f"{parts.path}{parts.query}{parts.fragment}".isascii():
        raise _refuse(RefusalReason.SYNTAX)
    if parts.scheme != "https":
        raise _refuse(RefusalReason.SCHEME)
    authority = parts.netloc
    if "@" in authority:
        raise _refuse(RefusalReason.CREDENTIALS)
    if authority.startswith("["):
        end = authority.find("]")
        host_part, port_part = authority[: end + 1], authority[end + 1 :]
    else:
        host_part, separator, rest = authority.partition(":")
        port_part = f"{separator}{rest}"
    port = HTTPS_PORT
    if port_part:
        digits = port_part[1:]
        if port_part[0] != ":" or not digits.isdigit() or not digits.isascii():
            raise _refuse(RefusalReason.PORT)
        port = int(digits)
    if port not in _allowed_ports():
        raise _refuse(RefusalReason.PORT)
    host, literal = _check_host(host_part)
    target = parts.path or "/"
    if parts.query:
        target = f"{target}?{parts.query}"
    return Destination(host=host, port=port, target=target, ip_literal=literal)


def resolve(destination: Destination) -> tuple[IPAddress, ...]:
    """Resolve the host once and check every address it returns."""
    if destination.ip_literal is not None:
        return (destination.ip_literal,)
    try:
        answer = socket.getaddrinfo(
            destination.host,
            destination.port,
            0,
            socket.SOCK_STREAM,
            socket.IPPROTO_TCP,
        )
    except (OSError, UnicodeError):
        raise _refuse(RefusalReason.DNS) from None
    if not answer:
        raise _refuse(RefusalReason.DNS)
    addresses: list[IPAddress] = []
    for *_, sockaddr in answer:
        try:
            address = _parse(str(sockaddr[0]))
        except ValueError:
            raise _refuse(RefusalReason.ADDRESS) from None
        if not is_allowed_address(address):
            raise _refuse(RefusalReason.ADDRESS)
        if address not in addresses:
            addresses.append(address)
    return tuple(addresses)


def _parse(text: str) -> IPAddress:
    if ":" in text:
        return IPv6Address(text)
    return IPv4Address(text)


def validate_destination(url: str) -> Destination:
    """Check a URL and every address its host resolves to now.

    For registration-time checks. A later ``request`` resolves and
    checks again, so this result is never trusted for a connection.
    """
    destination = validate_url(url)
    resolve(destination)
    return destination


def _check_request_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    checked = dict(headers or {})
    if any(name.lower() == "host" for name in checked):
        raise ValueError("The Host header is set by the outbound client.")
    return checked


def _read_body(response: urllib3.BaseHTTPResponse, limit: int) -> bytes:
    length = response.headers.get("content-length")
    if length is not None and length.strip().isdigit() and int(length) > limit:
        raise ResponseTooLarge
    chunks: list[bytes] = []
    total = 0
    while total <= limit:
        chunk = response.read(
            min(_READ_CHUNK_BYTES, limit + 1 - total), decode_content=False
        )
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    if total > limit:
        raise ResponseTooLarge
    return b"".join(chunks)


def _failure(error: Exception) -> OutboundRequestFailed:
    # NewConnectionError subclasses urllib3's TimeoutError, so it comes first.
    if isinstance(error, (NewConnectionError, ConnectionError)):
        reason = FailureReason.CONNECTION
    elif isinstance(error, (Urllib3TimeoutError, TimeoutError)):
        reason = FailureReason.TIMEOUT
    elif isinstance(error, SSLError):
        reason = FailureReason.TLS
    elif isinstance(error, (ProtocolError, http.client.HTTPException)):
        reason = FailureReason.PROTOCOL
    else:
        reason = FailureReason.CONNECTION
    logger.warning("Outbound request failed: %s.", reason)
    return OutboundRequestFailed(reason)


def request(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
) -> OutboundResponse:
    """Send one request under the rules above and return the response.

    A 3xx response is returned as it is, never followed. Raises
    ``DestinationRefused`` before any connection, ``OutboundRequestFailed``
    for a timeout, TLS, or connection error, and ``ResponseTooLarge``.
    """
    if method not in ALLOWED_METHODS:
        raise ValueError("Unsupported method for the outbound client.")
    request_headers = _check_request_headers(headers)
    destination = validate_url(url)
    address = resolve(destination)[0]
    request_headers["Host"] = destination.host_header
    request_headers["Accept-Encoding"] = "identity"
    is_literal = destination.ip_literal is not None
    pool = urllib3.HTTPSConnectionPool(
        host=str(address),
        port=destination.port,
        timeout=urllib3.Timeout(
            connect=settings.OUTBOUND_HTTP_CONNECT_TIMEOUT_SECONDS,
            read=settings.OUTBOUND_HTTP_READ_TIMEOUT_SECONDS,
        ),
        maxsize=1,
        block=True,
        retries=False,
        cert_reqs="CERT_REQUIRED",
        ca_certs=certifi.where(),
        assert_hostname=destination.host,
        server_hostname=None if is_literal else destination.host,
    )
    try:
        try:
            response = pool.urlopen(
                method,
                destination.target,
                body=body,
                headers=request_headers,
                retries=False,
                redirect=False,
                preload_content=False,
                decode_content=False,
            )
        except (Urllib3HTTPError, OSError, http.client.HTTPException) as error:
            raise _failure(error) from None
        try:
            try:
                content = _read_body(
                    response, settings.OUTBOUND_HTTP_MAX_RESPONSE_BYTES
                )
            except (Urllib3HTTPError, OSError, http.client.HTTPException) as error:
                raise _failure(error) from None
        finally:
            response.release_conn()
        return OutboundResponse(
            status=response.status,
            headers=dict(response.headers),
            body=content,
        )
    finally:
        pool.close()
