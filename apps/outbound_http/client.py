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
- ``OUTBOUND_HTTP_TOTAL_TIMEOUT_SECONDS`` bounds the whole exchange
  (connect, TLS, headers, and body) by the wall clock: a timer shuts the
  socket down, so a server that drips bytes or sends endless interim
  responses cannot hold a worker. Name resolution is not under it: it is
  bounded by the system resolver's timeout and the calling task's Celery
  time limit, since a resolver call cannot be stopped without leaving a
  thread behind.
- urllib3 percent-encodes some characters in the target (``[`` becomes
  ``%5B``). A ``%`` not followed by two hex digits is refused, because
  urllib3 would encode every ``%`` in the target.
- Errors and log lines carry a fixed reason code, never the URL or an
  address: webhook URLs often hold secrets. urllib3's own log records for
  these requests, which name the target, host, and address, are dropped
  (``install_log_filter``, run from the app's ``ready()``).
"""

import contextlib
import contextvars
import http.client
import logging
import re
import socket
import ssl
import threading
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from ipaddress import IPv4Address, IPv6Address
from urllib.parse import urlsplit

import certifi
import urllib3
import urllib3.connection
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
_MAX_PORT_DIGITS = 5
_BAD_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
# RFC 9110 token characters, for header names.
_TOKEN_CHARACTERS = frozenset(
    "!#$%&'*+-.^_`|~0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
)
# Visible ASCII, space, and tab, for header values.
_VALUE_CHARACTERS = frozenset(chr(c) for c in range(0x20, 0x7F)) | {"\t"}
# Headers the client sets or that only the HTTP layer may set.
_CLIENT_OWNED_HEADERS = frozenset(
    {"host", "accept-encoding", "content-length", "transfer-encoding", "connection"}
)
_BODILESS_STATUSES = frozenset({204, 304})
# The loggers urllib3 writes to. Their records name the request target,
# host, and address, so records for this client's requests are dropped.
URLLIB3_LOGGERS = (
    "urllib3",
    "urllib3.connection",
    "urllib3.connectionpool",
    "urllib3.poolmanager",
    "urllib3.response",
    "urllib3.util.retry",
    "urllib3.util.ssl_",
    "urllib3.contrib.pyopenssl",
    "urllib3.http2.connection",
)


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
    # Left out of the repr: webhook secrets live in the path and query.
    target: str = field(repr=False)
    ip_literal: IPAddress | None = None

    @property
    def host_header(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return host if self.port == HTTPS_PORT else f"{host}:{self.port}"


class ResponseHeaders(Mapping[str, str]):
    """Read-only response headers. Keys are lowercase; lookups ignore case.

    A header the server sent more than once is joined with ", ".
    """

    __slots__ = ("_items",)

    def __init__(self, source: Mapping[str, str]) -> None:
        items: dict[str, str] = {}
        for name in source:
            key = name.lower()
            value = source[name]
            items[key] = f"{items[key]}, {value}" if key in items else value
        self._items = items

    def __getitem__(self, key: str) -> str:
        if not isinstance(key, str):
            raise KeyError(key)
        return self._items[key.lower()]

    def __iter__(self) -> Iterator[str]:
        return iter(self._items)

    def __len__(self) -> int:
        return len(self._items)

    def __repr__(self) -> str:
        return f"ResponseHeaders({self._items!r})"


@dataclass(frozen=True, slots=True)
class OutboundResponse:
    status: int
    headers: ResponseHeaders
    body: bytes


# Set only by ``refusals_unlogged``: a caller that parses a URL to show it,
# and sends nothing, keeps every check but not the refusal warning.
# ``request`` clears it, so a send always logs its refusal.
_REFUSALS_UNLOGGED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "outbound_http_refusals_unlogged", default=False
)


@contextlib.contextmanager
def refusals_unlogged() -> Iterator[None]:
    """Leave out the refusal warning for every refusal raised inside,
    except inside ``request``, which always logs it.

    For a parse-only display read that sends nothing, such as an API read
    showing the host a check would use (#470), around ``validate_url``.
    Every check still runs and still raises; only the log line is left
    out. Never wrap ``request``, a registration's destination check, or
    a task in it.
    """
    token = _REFUSALS_UNLOGGED.set(True)
    try:
        yield
    finally:
        _REFUSALS_UNLOGGED.reset(token)


def _refuse(reason: RefusalReason) -> DestinationRefused:
    if not _REFUSALS_UNLOGGED.get():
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
    if _BAD_ESCAPE.search(parts.path) or _BAD_ESCAPE.search(parts.query):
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
        if (
            port_part[0] != ":"
            or not digits.isascii()
            or not digits.isdigit()
            or len(digits) > _MAX_PORT_DIGITS
        ):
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


_HEADER_REFUSED = "A request header name or value is not allowed."
_HEADER_OWNED = (
    "Host, Accept-Encoding, Content-Length, Transfer-Encoding, and "
    "Connection are set by the outbound client."
)


def _check_request_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    """Copy the caller's headers, refusing unsafe or client-owned ones.

    The errors never name the header or its value, which may be a secret.
    """
    checked: dict[str, str] = {}
    seen: set[str] = set()
    for name, value in (headers or {}).items():
        if (
            not isinstance(name, str)
            or not isinstance(value, str)
            or not name
            or not set(name) <= _TOKEN_CHARACTERS
            or not set(value) <= _VALUE_CHARACTERS
        ):
            raise ValueError(_HEADER_REFUSED)
        lowered = name.lower()
        if lowered in _CLIENT_OWNED_HEADERS:
            raise ValueError(_HEADER_OWNED)
        if lowered in seen:
            # Two names that differ only in case would both be sent.
            raise ValueError(_HEADER_REFUSED)
        seen.add(lowered)
        checked[name] = value
    return checked


# Set while this client's request runs, in its thread or task.
_IN_REQUEST: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "outbound_http_in_request", default=False
)
_DEADLINE: contextvars.ContextVar["_Deadline | None"] = contextvars.ContextVar(
    "outbound_http_deadline", default=None
)


class _DropOwnRequests(logging.Filter):
    """Drop urllib3's records for this client's requests; keep all others."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not _IN_REQUEST.get()


_LOG_FILTER = _DropOwnRequests()


def install_log_filter() -> None:
    """Put the filter on every urllib3 logger. Safe to call more than once.

    A logger's filters see only the records it creates, not its children's,
    so each module logger gets the filter, including any not listed that
    exists already.
    """
    names = set(URLLIB3_LOGGERS) | {
        name
        for name in logging.root.manager.loggerDict
        if name == "urllib3" or name.startswith("urllib3.")
    }
    for name in sorted(names):
        log = logging.getLogger(name)
        if _LOG_FILTER not in log.filters:
            log.addFilter(_LOG_FILTER)


class _Deadline:
    """A wall-clock limit on one request. When it passes, a timer shuts
    the connection's socket down, which ends any blocked read.

    It keeps a duplicate of each socket's descriptor: TLS takes over the
    original socket object, but shutting down the duplicate still ends
    the connection, during the TLS handshake too.
    """

    def __init__(self, seconds: float) -> None:
        self._ends = time.monotonic() + seconds
        self._lock = threading.Lock()
        self._sockets: list[socket.socket] = []
        self.expired = False
        self._timer = threading.Timer(seconds, self._expire)
        self._timer.daemon = True

    def start(self) -> None:
        self._timer.start()

    def cancel(self) -> None:
        self._timer.cancel()
        with self._lock:
            for sock in self._sockets:
                sock.close()
            self._sockets.clear()

    def track(self, sock: socket.socket) -> None:
        with self._lock:
            duplicate = sock.dup()
            self._sockets.append(duplicate)
            if self.expired:
                _shut(duplicate)

    def passed(self) -> bool:
        return self.expired or time.monotonic() >= self._ends

    def _expire(self) -> None:
        with self._lock:
            self.expired = True
            for sock in self._sockets:
                _shut(sock)


def _shut(sock: socket.socket) -> None:
    # The reader in the other thread then sees the end of the stream.
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


class _DeadlineHTTPSConnection(urllib3.connection.HTTPSConnection):
    """urllib3's connection, with its socket handed to the request's deadline."""

    def _new_conn(self) -> socket.socket:
        sock = super()._new_conn()
        deadline = _DEADLINE.get()
        if deadline is not None:
            try:
                deadline.track(sock)
            except OSError:
                # No descriptor left for the duplicate: never connect
                # without the deadline.
                sock.close()
                raise _failed(FailureReason.CONNECTION) from None
        return sock


def _has_no_body(method: str, status: int) -> bool:
    """True when the body is never read: a HEAD, 1xx, 204, or 304 response
    has none, and a 3xx is returned for its status and headers only."""
    return (
        method == "HEAD"
        or 100 <= status < 200
        or 300 <= status < 400
        or status in _BODILESS_STATUSES
    )


def _read_body(
    response: urllib3.BaseHTTPResponse, limit: int, deadline: _Deadline
) -> bytes:
    length = response.headers.get("content-length")
    if length is not None and length.strip().isdigit() and int(length) > limit:
        raise ResponseTooLarge
    chunks: list[bytes] = []
    total = 0
    while total <= limit:
        if deadline.passed():
            raise _timed_out()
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


def _wrapped(error: BaseException) -> BaseException | None:
    """The error a urllib3 ProtocolError wraps, if any."""
    if len(error.args) > 1 and isinstance(error.args[1], BaseException):
        return error.args[1]
    return error.__cause__ or error.__context__


def _reason(error: BaseException) -> FailureReason:
    # NewConnectionError subclasses urllib3's TimeoutError, so it comes first.
    if isinstance(error, (NewConnectionError, ConnectionError)):
        return FailureReason.CONNECTION
    if isinstance(error, (Urllib3TimeoutError, TimeoutError)):
        return FailureReason.TIMEOUT
    if isinstance(error, (SSLError, ssl.SSLError)):
        return FailureReason.TLS
    if isinstance(error, ProtocolError):
        # With retries off, urllib3 wraps a reset or abort in ProtocolError.
        inner = _wrapped(error)
        if isinstance(inner, ssl.SSLError):
            return FailureReason.TLS
        if isinstance(inner, OSError):
            return FailureReason.CONNECTION
        return FailureReason.PROTOCOL
    if isinstance(error, http.client.HTTPException):
        return FailureReason.PROTOCOL
    return FailureReason.CONNECTION


def _failure(error: BaseException, deadline: _Deadline) -> OutboundRequestFailed:
    if deadline.passed():
        return _timed_out()
    reason = _reason(error)
    logger.warning("Outbound request failed: %s.", reason)
    return OutboundRequestFailed(reason)


def _failed(reason: FailureReason) -> OutboundRequestFailed:
    logger.warning("Outbound request failed: %s.", reason)
    return OutboundRequestFailed(reason)


def _timed_out() -> OutboundRequestFailed:
    return _failed(FailureReason.TIMEOUT)


_TRANSPORT_ERRORS = (Urllib3HTTPError, OSError, http.client.HTTPException)


def request(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
) -> OutboundResponse:
    """Send one request under the rules above and return the response.

    A refusal is always logged here, even inside ``refusals_unlogged``.

    A 3xx response is returned with its status and headers, never
    followed, and its body is not read. A HEAD, 1xx, 204, or 304 response
    has no body. Raises ``DestinationRefused`` before
    any connection, ``OutboundRequestFailed`` for a timeout (including the
    total deadline), TLS, or connection error, ``ResponseTooLarge``, and
    ``ValueError`` (with fixed text) for a bad method or header.
    """
    token = _REFUSALS_UNLOGGED.set(False)
    try:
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
            pool.ConnectionCls = _DeadlineHTTPSConnection
            # The request's context variables are set in a copy of the
            # caller's context, so nothing (a thread that cannot start, a
            # Celery soft time limit mid-cleanup) can leave them set in the
            # caller's: a leaked flag would drop every later urllib3 record.
            context = contextvars.copy_context()
            return context.run(
                _guarded, pool, method, destination, request_headers, body
            )
        finally:
            pool.close()
    finally:
        _REFUSALS_UNLOGGED.reset(token)


def _guarded(
    pool: urllib3.HTTPSConnectionPool,
    method: str,
    destination: Destination,
    headers: dict[str, str],
    body: bytes | None,
) -> OutboundResponse:
    """Run one exchange under the total deadline. Called in a copied context."""
    _IN_REQUEST.set(True)
    deadline = _Deadline(settings.OUTBOUND_HTTP_TOTAL_TIMEOUT_SECONDS)
    _DEADLINE.set(deadline)
    try:
        try:
            deadline.start()
        except RuntimeError:
            # No thread for the timer: never send without the deadline.
            raise _failed(FailureReason.CONNECTION) from None
        return _exchange(pool, method, destination, headers, body, deadline)
    finally:
        deadline.cancel()


def _exchange(
    pool: urllib3.HTTPSConnectionPool,
    method: str,
    destination: Destination,
    headers: dict[str, str],
    body: bytes | None,
    deadline: _Deadline,
) -> OutboundResponse:
    try:
        response = pool.urlopen(
            method,
            destination.target,
            body=body,
            headers=headers,
            retries=False,
            redirect=False,
            preload_content=False,
            decode_content=False,
        )
    except _TRANSPORT_ERRORS as error:
        raise _failure(error, deadline) from None
    try:
        if deadline.expired:
            # The timer shut the socket while headers arrived, so they
            # may be cut short.
            raise _timed_out()
        if _has_no_body(method, response.status):
            content = b""
        else:
            try:
                content = _read_body(
                    response, settings.OUTBOUND_HTTP_MAX_RESPONSE_BYTES, deadline
                )
            except _TRANSPORT_ERRORS as error:
                raise _failure(error, deadline) from None
    finally:
        response.release_conn()
    if deadline.expired:
        # The timer shut the socket, so the body may be cut short.
        raise _timed_out()
    return OutboundResponse(
        status=response.status,
        headers=ResponseHeaders(response.headers),
        body=content,
    )
