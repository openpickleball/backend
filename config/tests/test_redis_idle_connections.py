"""Valkey connections survive a server that drops idle clients (issue #468).

A connection left idle can be dropped by the server or the network without
the client seeing it. The next command then fails with a reset. The cache
and the broker check a connection with a PING before reusing it after an
idle spell, and retry once on a connection error, so the first call after
the idle spell reconnects instead of failing.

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
    'RETRY_ON_TIMEOUT': kwargs.get('retry_on_timeout'),
    'CONNECTION_HEALTH_CHECK_INTERVAL': connection.health_check_interval,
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
def test_broker_channel_checks_health_and_retries_once(case: str) -> None:
    values = _print(PRINT_BROKER_CHANNEL, CASES[case])
    assert values["HEALTH_CHECK_INTERVAL"] == HEALTH_CHECK_INTERVAL
    assert values["RETRY_ON_TIMEOUT"] is True
    assert values["CONNECTION_HEALTH_CHECK_INTERVAL"] == HEALTH_CHECK_INTERVAL
    assert values["CONNECTION_RETRIES"] == 1


def test_broker_transport_options() -> None:
    assert settings.CELERY_BROKER_TRANSPORT_OPTIONS == {
        "visibility_timeout": 3600,
        "socket_connect_timeout": 5,
        "health_check_interval": HEALTH_CHECK_INTERVAL,
        "retry_on_timeout": True,
    }
    options = celery_app.conf.broker_transport_options
    assert options["health_check_interval"] == HEALTH_CHECK_INTERVAL
    assert options["retry_on_timeout"] is True
    assert "socket_timeout" not in options
