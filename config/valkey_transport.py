"""The Celery broker transport: kombu's Valkey transport with a split retry (#468).

Valkey or the network can drop a connection left idle without the client
seeing it, and the next command on it then fails with a reset. The cache
retries such a command once on a new connection (``connection_retry()``,
in settings). The broker needs the same on some connections and must not
have it on others, and kombu's transport options set one policy for all.

kombu's redis channel keeps two pools, both built by
``Channel._connparams(asynchronous)``:

- ``pool`` (``asynchronous=False``) carries publishes (broadcasts
  included) and the worker's acks and unacked writes (``QoS.append``,
  ``ack``, ``reject``, and the restores). Here a connection idle since the
  last task gets a reset, and without a retry the worker loses the task it
  just popped: it is in neither the queue nor the unacked hash. This
  transport gives this pool ``connection_retry()``. A publish (LPUSH) whose
  reply was lost may then be sent twice, and tasks are already safe to run
  twice; the unacked and ack pipelines are safe to replay. (kombu would
  also stop batching publishes in one pipeline,
  ``_batch_publish_retry_safe``, but Celery never batches them.)
- ``async_pool`` (``asynchronous=True``) carries the worker's BRPOP, the
  subscriptions for broadcasts, and the channel's opening PING. kombu
  tracks that socket in its event loop, so a reconnect inside redis-py,
  which kombu cannot see, sends a second BRPOP and loses a popped task.
  This pool keeps no retry. kombu's own checks drop and reopen a stale
  BRPOP connection instead.

Only a connection error is retried, never a timeout, so connecting still
fails after one connect timeout. ``basic_get`` (RPOP on the sync pool)
could lose a message if its reply were lost and the command sent again;
the worker consumes with BRPOP, and no OPEN code calls ``basic_get``.

This relies on kombu's ``Channel._connparams(asynchronous)`` and its
``pool`` and ``async_pool`` split. ``config/tests/test_redis_idle_connections.py``
and ``config/tests/test_valkey_transport.py`` check both pools, so a kombu
upgrade that changes them fails the tests.
"""

from typing import Any

from kombu.transport import redis as kombu_redis
from redis.backoff import NoBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.retry import Retry


def connection_retry() -> Retry:
    """One retry, at once, on a connection error only.

    The cache and the broker's sync pool share it. A timeout is not
    retried, so a hung Valkey still fails after one socket timeout.
    redis-py copies it for each connection.
    """
    return Retry(NoBackoff(), 1, supported_errors=(RedisConnectionError,))


class Channel(kombu_redis.Channel):
    """kombu's redis channel with ``connection_retry()`` on its sync pool."""

    def _connparams(self, asynchronous: bool = False) -> dict[str, Any]:
        # kombu's stubs leave out this private method.
        connparams: dict[str, Any] = super()._connparams(  # type: ignore[misc]
            asynchronous=asynchronous
        )
        if not asynchronous:
            connparams["retry"] = connection_retry()
        return connparams


class Transport(kombu_redis.Transport):
    """kombu's redis transport with the channel above."""

    Channel = Channel
