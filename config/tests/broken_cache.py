"""The cache on a Valkey that refuses connections, or never answers (#933).

Django's real ``RedisCache``, with production's retry, on a real socket of this
machine. The timeouts are short, so a hanging Valkey does not make a slow test.
Tests count the commands and do not time them: a busy machine can stop a request
for longer than a wait.
"""

import socket
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
import redis

from config.tests.broken_valkey import FAULTS, Fault
from config.valkey_transport import connection_retry

__all__ = ["FAULTS", "SOCKET_SECONDS", "Fault", "broken_cache"]

SOCKET_SECONDS = 0.1


@contextmanager
def broken_cache(
    fault: Fault, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> Iterator[list[str]]:
    """Breaks the cache, and gives the name of each command sent to it."""
    commands: list[str] = []
    execute: Any = redis.Redis.execute_command

    def record(client: redis.Redis, *args: Any, **options: Any) -> Any:
        commands.append(str(args[0]))
        return execute(client, *args, **options)

    healthy = settings.CACHES
    # Nothing accepts, so a client connects and then waits.
    with socket.create_server(("127.0.0.1", 0)) as server:
        url = f"redis://127.0.0.1:{server.getsockname()[1]}/0"
        if fault == "refuses":
            server.close()
        with monkeypatch.context() as patch:
            patch.setattr(redis.Redis, "execute_command", record)
            settings.CACHES = {
                "default": {
                    "BACKEND": "django.core.cache.backends.redis.RedisCache",
                    "LOCATION": [url],
                    "OPTIONS": {
                        "socket_connect_timeout": SOCKET_SECONDS,
                        "socket_timeout": SOCKET_SECONDS,
                        "retry": connection_retry(),
                    },
                }
            }
            try:
                yield commands
            finally:
                settings.CACHES = healthy
