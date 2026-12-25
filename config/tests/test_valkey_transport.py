"""The broker transport retries on its sync pool only (issue #468).

A Valkey connection left idle can be dropped without the client seeing it,
so its next write gets a reset. These tests stand a fake connection in for
redis-py's: its first socket is dead (every write raises a reset, as after
an idle spell), and every later socket answers like Valkey. Nothing
connects to a server.
"""

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, ClassVar
from unittest import mock

import pytest
import redis
from django.conf import settings
from kombu import Connection

from config.valkey_transport import Transport


def _commands(data: bytes) -> list[list[bytes]]:
    """Split RESP arrays of bulk strings into commands."""
    lines = data.split(b"\r\n")
    commands: list[list[bytes]] = []
    index = 0
    while index < len(lines) and lines[index].startswith(b"*"):
        count = int(lines[index][1:])
        # Each argument is a "$len" line and its value.
        args = [lines[index + 2 + 2 * n] for n in range(count)]
        commands.append(args)
        index += 1 + 2 * count
    return commands


class FakeSocket:
    """A socket that is dead (resets on write) or answers like Valkey."""

    def __init__(self, dead: bool) -> None:
        self.dead = dead
        self.replies: list[object] = []
        self.queued = 0
        self.in_multi = False

    def sendall(self, data: bytes) -> None:
        if self.dead:
            raise ConnectionResetError(104, "Connection reset by peer")
        for command in _commands(data):
            self.replies.append(self._reply(command[0].upper()))

    def _reply(self, name: bytes) -> object:
        if name == b"MULTI":
            self.in_multi = True
            return b"OK"
        if name == b"EXEC":
            self.in_multi = False
            results, self.queued = [1] * self.queued, 0
            return results
        if self.in_multi:
            self.queued += 1
            return b"QUEUED"
        return {b"PING": b"PONG", b"LLEN": 0}.get(name, 1)

    def shutdown(self, how: int) -> None:
        pass

    def close(self) -> None:
        pass


class FakeConnection(redis.Connection):
    """redis-py's connection over FakeSocket. The first socket is dead."""

    sockets: ClassVar[list[FakeSocket]] = []

    def connect_check_health(
        self, check_health: bool = True, retry_socket_connect: bool = True
    ) -> None:
        if self._sock:
            return
        sock = FakeSocket(dead=not FakeConnection.sockets)
        FakeConnection.sockets.append(sock)
        # redis-py's stubs type the socket as None; the fake stands in.
        self._sock = sock  # type: ignore[assignment]

    def read_response(self, *args: Any, **kwargs: Any) -> object:
        assert isinstance(self._sock, FakeSocket)
        return self._sock.replies.pop(0)


@pytest.fixture
def channel() -> Iterator[Any]:
    FakeConnection.sockets = []
    # Nothing listens here, so no command can reach a developer's Valkey.
    conn = Connection(
        "redis://127.0.0.1:9/0",
        transport=Transport,
        transport_options=settings.CELERY_BROKER_TRANSPORT_OPTIONS,
    )
    with mock.patch.object(redis.Redis, "ping", return_value=True):
        # kombu's stubs type it as StdChannel, which lacks the pools.
        channel: Any = conn.default_channel
    channel.pool.connection_class = FakeConnection
    channel.async_pool.connection_class = FakeConnection
    yield channel
    # Closing the channel restores delivered messages to the queue, on a new
    # pool with redis-py's real connection. Nothing real was delivered: the
    # only tag is a made-up one, so it is dropped first.
    channel.qos._delivered.clear()
    conn.release()


def test_unacked_write_survives_a_dropped_connection(channel: Any) -> None:
    # The write that lost the first task after an idle spell.
    message = SimpleNamespace(
        delivery_info={"exchange": "default", "routing_key": "default"},
        _raw={"body": "made-up"},
    )
    channel.qos.append(message, "tag-1")
    assert "tag-1" in channel.qos._delivered
    # The dead socket failed, and the retry wrote on a new one.
    assert [sock.dead for sock in FakeConnection.sockets] == [True, False]


def test_sync_pool_command_survives_a_dropped_connection(channel: Any) -> None:
    with channel.conn_or_acquire() as client:
        assert client.llen("default") == 0
    assert [sock.dead for sock in FakeConnection.sockets] == [True, False]


def test_async_pool_never_retries(channel: Any) -> None:
    # BRPOP and pub/sub: a reconnect kombu cannot see would lose tasks.
    client = redis.Redis(connection_pool=channel.async_pool)
    with pytest.raises(redis.exceptions.ConnectionError):
        client.llen("default")
    assert [sock.dead for sock in FakeConnection.sockets] == [True]
