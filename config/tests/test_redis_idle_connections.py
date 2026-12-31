"""Valkey connections survive a server that drops idle clients (issue #468).

A connection left idle can be dropped by the server or the network without
the client seeing it. The next command then fails with a reset. The cache
checks a connection with a PING before reusing it after an idle spell, and
retries once on a connection error, so the first call after the idle spell
reconnects instead of failing. The broker gets the same health check. Its
sync pool (publishes, and the worker's acks and unacked writes) retries
like the cache, or a worker loses the first task after an idle spell. Its
async pool (the worker's BRPOP and pub/sub) never retries: a reconnect
hidden from kombu there loses task messages.

Settings are read once at import, and the test run replaces the cache and
the broker, so each case loads the production settings in a fresh process.
Building a pool or a connection opens no socket. The broker channel pings
on open, so that one call is stubbed. Every URL and password is made up.
"""

import json
import ssl

import pytest
from django.conf import settings

from config import celery_app
from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _run

HEALTH_CHECK_INTERVAL = 25

# Builds a connection the way the cache does, through Django's pool.
PRINT_CACHE_CONNECTION = """
import json
import django
from django.core.cache import caches
django.setup()
pool = caches['default']._cache._get_connection_pool(write=True)
connection = pool.make_connection()
retry = connection.retry
print(json.dumps({
    'HEALTH_CHECK_INTERVAL': connection.health_check_interval,
    'RETRIES': retry.get_retries(),
    'BACKOFF': type(retry._backoff).__name__,
    'SUPPORTED_ERRORS': sorted(
        f'{error.__module__}.{error.__qualname__}'
        for error in retry._supported_errors
    ),
    'SOCKET_TIMEOUT': connection.socket_timeout,
    'SOCKET_CONNECT_TIMEOUT': connection.socket_connect_timeout,
}))
"""

# Opens the broker channel through each of Celery's connections (beat's
# producer uses the write one, the worker the read one) and makes one
# connection from each of its pools. The pools are real; only the opening
# PING is stubbed, so no broker is needed.
PRINT_BROKER_CHANNELS = """
import json
from unittest import mock
import django
import redis
django.setup()
from django.conf import settings
from config import celery_app


def describe(connection):
    retry = connection.retry
    return {
        'CLASS_IS_SSL': isinstance(connection, redis.SSLConnection),
        'CERT_REQS': int(getattr(connection, 'cert_reqs', -1)),
        'HEALTH_CHECK_INTERVAL': connection.health_check_interval,
        'RETRIES': retry.get_retries(),
        'SUPPORTED_ERRORS': sorted(
            f'{error.__module__}.{error.__qualname__}'
            for error in retry._supported_errors
        ) if retry.get_retries() else [],
        'SOCKET_TIMEOUT': connection.socket_timeout,
        'SOCKET_CONNECT_TIMEOUT': connection.socket_connect_timeout,
    }


def channel_of(conn):
    with mock.patch.object(redis.Redis, 'ping', return_value=True):
        channel = conn.default_channel
    transport = type(conn.transport)
    return {
        'TRANSPORT': f'{transport.__module__}.{transport.__qualname__}',
        'POOL': describe(channel.pool.make_connection()),
        'ASYNC_POOL': describe(channel.async_pool.make_connection()),
    }


report = {
    'SETTING': getattr(settings, 'CELERY_BROKER_TRANSPORT', None),
    'WRITE': channel_of(celery_app.connection_for_write()),
    'READ': channel_of(celery_app.connection_for_read()),
}
if len(__import__('sys').argv) > 1:
    from config.operations import _broker_connection
    report['OPERATIONS'] = channel_of(_broker_connection())
print(json.dumps(report))
"""

CASES = {
    "local": LOCAL_DEBUG,
    "production": PRODUCTION_LIKE,
}


def _print(script: str, values: dict[str, str], *args: str) -> dict[str, object]:
    result = _run(["-c", script, *args], values)
    if result.returncode != 0:
        # The error text may carry the password, so it is not shown.
        raise AssertionError("the connection failed to build")
    printed: dict[str, object] = json.loads(result.stdout)
    return printed


@pytest.mark.parametrize("case", CASES)
def test_cache_connection_checks_health_and_retries_once(case: str) -> None:
    values = _print(PRINT_CACHE_CONNECTION, CASES[case])
    assert values["HEALTH_CHECK_INTERVAL"] == HEALTH_CHECK_INTERVAL
    assert values["RETRIES"] == 1
    assert values["BACKOFF"] == "NoBackoff"
    # Not TimeoutError: a hung Valkey still fails after one socket timeout.
    assert values["SUPPORTED_ERRORS"] == ["redis.exceptions.ConnectionError"]
    # A hung Valkey holds one of two web workers for this long (#933).
    assert values["SOCKET_TIMEOUT"] == 2
    assert values["SOCKET_CONNECT_TIMEOUT"] == 2


TRANSPORT = "config.valkey_transport.Transport"
CONNECTION_ERROR_ONLY = ["redis.exceptions.ConnectionError"]


def _check_pools(channel: dict[str, dict[str, object]], *, tls: bool) -> None:
    pool, async_pool = channel["POOL"], channel["ASYNC_POOL"]
    # Publishes, acks, and the unacked writes: one retry, at once, on a
    # connection error only, like the cache.
    assert pool["HEALTH_CHECK_INTERVAL"] == HEALTH_CHECK_INTERVAL
    assert pool["RETRIES"] == 1
    assert pool["SUPPORTED_ERRORS"] == CONNECTION_ERROR_ONLY
    # BRPOP and pub/sub: a retry would reconnect under kombu and lose tasks.
    assert async_pool["HEALTH_CHECK_INTERVAL"] == HEALTH_CHECK_INTERVAL
    assert async_pool["RETRIES"] == 0
    for connection in (pool, async_pool):
        assert connection["CLASS_IS_SSL"] is tls
        if tls:
            assert connection["CERT_REQS"] == int(ssl.CERT_REQUIRED)


@pytest.mark.parametrize("case", CASES)
def test_broker_pools_split_the_retry(case: str) -> None:
    values = _print(PRINT_BROKER_CHANNELS, CASES[case])
    assert values["SETTING"] == "config.valkey_transport:Transport"
    tls = case == "production"
    for name in ("WRITE", "READ"):
        channel = values[name]
        assert isinstance(channel, dict)
        assert channel["TRANSPORT"] == TRANSPORT
        _check_pools(channel, tls=tls)
        assert channel["POOL"]["SOCKET_CONNECT_TIMEOUT"] == 5


@pytest.mark.parametrize("case", CASES)
def test_operations_broker_connection_gives_up_fast(case: str) -> None:
    # As its docstring says: 2 second socket timeouts, and a reset is
    # retried once, at once, only on the sync pool's commands. The opening
    # PING and reply reads (the async pool) never are, and no timeout is.
    values = _print(PRINT_BROKER_CHANNELS, CASES[case], "operations")
    channel = values["OPERATIONS"]
    assert isinstance(channel, dict)
    assert channel["TRANSPORT"] == TRANSPORT
    _check_pools(channel, tls=case == "production")
    for pool in ("POOL", "ASYNC_POOL"):
        assert channel[pool]["SOCKET_TIMEOUT"] == 2
        assert channel[pool]["SOCKET_CONNECT_TIMEOUT"] == 2


def test_broker_transport_options() -> None:
    assert settings.CELERY_BROKER_TRANSPORT_OPTIONS == {
        "visibility_timeout": 3600,
        "socket_connect_timeout": 5,
        "health_check_interval": HEALTH_CHECK_INTERVAL,
    }
    options = celery_app.conf.broker_transport_options
    assert options["health_check_interval"] == HEALTH_CHECK_INTERVAL
    assert "retry_on_timeout" not in options
    assert "socket_timeout" not in options
