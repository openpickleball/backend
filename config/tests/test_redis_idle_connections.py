"""Valkey connections survive a server that drops idle clients (issue #468).

A connection left idle can be dropped by the server or the network without
the client seeing it. The next command then fails with a reset. The cache
checks a connection with a PING before reusing it after an idle spell, and
retries once on a connection error, so the first call after the idle spell
reconnects instead of failing. The broker gets the same health check but no
redis-py retry: a reconnect hidden from kombu under a worker's BRPOP loses
task messages. Publishes recover through kombu's own publish retry.

Settings are read once at import, and the test run replaces the cache and
the broker, so each case loads the production settings in a fresh process.
Building a pool or a connection opens no socket. The broker channel pings
on open, so that one call is stubbed. Every URL and password is made up.
"""

import json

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
}))
"""

# Opens the channel beat's producer uses. Its pool is real; only the
# opening PING is stubbed, so no broker is needed.
PRINT_BROKER_CHANNEL = """
import json
from unittest import mock
import django
import redis
django.setup()
from config import celery_app
with mock.patch.object(redis.Redis, 'ping', return_value=True):
    conn = celery_app.connection_for_write()
    channel = conn.default_channel
kwargs = channel.pool.connection_kwargs
connection = channel.pool.make_connection()
print(json.dumps({
    'HEALTH_CHECK_INTERVAL': kwargs.get('health_check_interval'),
    'RETRY_ON_TIMEOUT': bool(kwargs.get('retry_on_timeout')),
    'RETRY_SET': kwargs.get('retry') is not None,
    'CONNECTION_HEALTH_CHECK_INTERVAL': connection.health_check_interval,
    'CONNECTION_RETRIES': connection.retry.get_retries(),
}))
"""

# The Operations page's bounded broker connection (ADR 0066: no retries).
PRINT_OPERATIONS_CHANNEL = """
import json
from unittest import mock
import django
import redis
django.setup()
from config.operations import _broker_connection
with mock.patch.object(redis.Redis, 'ping', return_value=True):
    conn = _broker_connection()
    channel = conn.default_channel
kwargs = channel.pool.connection_kwargs
connection = channel.pool.make_connection()
print(json.dumps({
    'RETRY_ON_TIMEOUT': bool(kwargs.get('retry_on_timeout')),
    'CONNECTION_RETRIES': connection.retry.get_retries(),
}))
"""

CASES = {
    "local": LOCAL_DEBUG,
    "production": PRODUCTION_LIKE,
}


def _print(script: str, values: dict[str, str]) -> dict[str, object]:
    result = _run(["-c", script], values)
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
    assert values["SOCKET_TIMEOUT"] == 5


@pytest.mark.parametrize("case", CASES)
def test_broker_channel_checks_health_without_a_redis_retry(case: str) -> None:
    values = _print(PRINT_BROKER_CHANNEL, CASES[case])
    assert values["HEALTH_CHECK_INTERVAL"] == HEALTH_CHECK_INTERVAL
    assert values["CONNECTION_HEALTH_CHECK_INTERVAL"] == HEALTH_CHECK_INTERVAL
    # A retry reconnects under kombu's BRPOP and loses task messages.
    assert values["RETRY_ON_TIMEOUT"] is False
    assert values["RETRY_SET"] is False
    assert values["CONNECTION_RETRIES"] == 0


@pytest.mark.parametrize("case", CASES)
def test_operations_broker_connection_has_no_redis_retry(case: str) -> None:
    values = _print(PRINT_OPERATIONS_CHANNEL, CASES[case])
    assert values["RETRY_ON_TIMEOUT"] is False
    assert values["CONNECTION_RETRIES"] == 0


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
