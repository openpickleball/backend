"""Fixtures that keep the outbound client's tests off the network.

Every test here runs with name resolution and the connection pool
replaced. A test that needs an answer sets one; anything else fails
loudly instead of reaching a real host.
"""

import socket
from collections.abc import Mapping
from dataclasses import dataclass, field

import pytest
import urllib3

type SockAddr = tuple[str, int] | tuple[str, int, int, int]
type AddrInfo = tuple[socket.AddressFamily, socket.SocketKind, int, str, SockAddr]


def addrinfo(*addresses: str, port: int = 443) -> list[AddrInfo]:
    """Build a getaddrinfo answer for the given address strings."""
    answer: list[AddrInfo] = []
    for address in addresses:
        if ":" in address:
            answer.append(
                (
                    socket.AF_INET6,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    "",
                    (address, port, 0, 0),
                )
            )
        else:
            answer.append(
                (
                    socket.AF_INET,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    "",
                    (address, port),
                )
            )
    return answer


@dataclass
class FakeDNS:
    """Stands in for socket.getaddrinfo, answering from a fixed table."""

    answers: dict[str, list[AddrInfo]] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)
    # The address family each call asked for (0 is any).
    families: list[int] = field(default_factory=list)
    error: OSError | None = None

    def __call__(
        self,
        host: str,
        port: object,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[AddrInfo]:
        self.calls.append(host)
        self.families.append(family)
        if self.error is not None:
            raise self.error
        if host not in self.answers:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return self.answers[host]


@dataclass
class FakeResponse:
    """The parts of urllib3's response the client reads."""

    status: int = 200
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""
    released: bool = False
    closed: bool = False
    _offset: int = 0

    @property
    def unread(self) -> bytes:
        return self.body[self._offset :]

    def read(self, amt: int | None = None, decode_content: bool | None = None) -> bytes:
        end = len(self.body) if amt is None else self._offset + amt
        chunk = self.body[self._offset : end]
        self._offset += len(chunk)
        return chunk

    def release_conn(self) -> None:
        self.released = True

    def close(self) -> None:
        self.closed = True


@dataclass
class UrlopenCall:
    method: str
    url: str
    body: bytes | None
    headers: Mapping[str, str]
    kwargs: dict[str, object]


@dataclass
class FakePoolFactory:
    """Stands in for one of urllib3's pool classes and records every pool."""

    response: FakeResponse = field(default_factory=FakeResponse)
    error: Exception | None = None
    created: list[dict[str, object]] = field(default_factory=list)
    calls: list[UrlopenCall] = field(default_factory=list)
    closed: int = 0

    def __call__(
        self, host: str, port: int | None = None, **kwargs: object
    ) -> "FakePool":
        self.created.append({"host": host, "port": port, **kwargs})
        return FakePool(self)


@dataclass
class FakePool:
    factory: FakePoolFactory

    def urlopen(
        self,
        method: str,
        url: str,
        body: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        **kwargs: object,
    ) -> FakeResponse:
        self.factory.calls.append(
            UrlopenCall(method, url, body, dict(headers or {}), kwargs)
        )
        if self.factory.error is not None:
            raise self.factory.error
        return self.factory.response

    def close(self) -> None:
        self.factory.closed += 1


@pytest.fixture(autouse=True)
def dns(monkeypatch: pytest.MonkeyPatch) -> FakeDNS:
    fake = FakeDNS()
    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return fake


@pytest.fixture(autouse=True)
def pool(monkeypatch: pytest.MonkeyPatch) -> FakePoolFactory:
    fake = FakePoolFactory()
    monkeypatch.setattr(urllib3, "HTTPSConnectionPool", fake)
    return fake


@pytest.fixture(autouse=True)
def plain_pool(monkeypatch: pytest.MonkeyPatch) -> FakePoolFactory:
    """The plain http pool, used only for the sandbox receiver (ADR 0138)."""
    fake = FakePoolFactory()
    monkeypatch.setattr(urllib3, "HTTPConnectionPool", fake)
    return fake
