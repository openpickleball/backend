# 0093. One retry on the broker's sync pool, none on its waiting connection

- Status: Proposed
- Date: 2026-12-05
- Amended by: issue #933, 2026-12-30 (the cache's connect and socket timeouts are 2 seconds, not 5; the broker's did not change, see [ADR 0030](0030-api-throttling.md))

This answers issue #468. It amends [ADR 0066](0066-staff-operations-page.md) (the Operations page's broker checks).

## Context

Production's Valkey closed client connections idle for 5 minutes (DigitalOcean's default `valkey_timeout` of 300 seconds), and beat sends the heartbeat every 5 minutes. On 2026-12-04, each time after about 5 idle minutes, beat failed to send a periodic task (`SchedulingError` while publishing) and the heartbeat's cache write failed (`ConnectionError`). The logs carry only the exception type, so the cause is inferred from the timing. The cluster is now at 0, but that setting lives only in DigitalOcean.

A server that closes a connection cleanly is already survived: redis-py checks a pooled connection before it hands it out. A connection dropped without the client seeing it is not: the command goes out and the read gets a reset. That matches the production failures. Reproduced locally with a proxy that resets idle connections:

- The cache write after an idle spell failed.
- A real worker lost the first task it received after an idle spell. kombu takes the task off the queue with BRPOP, then writes it to the unacked hash on a second pooled connection. That write hit the reset, so the task was in neither place. This also happens on the code before #468.

redis-py's health check (`health_check_interval`) pings an idle connection before use, but a failed ping raises unless the connection has a retry. Neither Django's cache nor kombu sets one.

## Decision

- The cache gets `health_check_interval` 25 and one retry, at once, on `ConnectionError` only (`config.valkey_transport.connection_retry()`).
- Celery uses OPEN's broker transport, `config.valkey_transport:Transport` (`CELERY_BROKER_TRANSPORT`), a subclass of kombu's redis transport. Its sync pool (publishes, broadcast PUBLISH, acks, the unacked writes, queue lengths) gets the same retry. Its async pool (the worker's BRPOP connection and its subscriptions) gets none.
- The broker keeps `health_check_interval` 25, kombu's default, set explicitly. `retry_on_timeout` is never set.

## Consequences

- A cache write, a publish, and the worker's ack and unacked writes survive one dropped connection. With a real worker behind the reset proxy, every task ran, over plain and TLS connections.
- A timeout is never retried. Connecting to an unreachable Valkey still fails after one 5 second connect timeout, and a hung Valkey fails a cache call after one 5 second socket timeout. The broker sets no socket timeout, as before.
- A command whose reply was lost may run twice: a throttle's INCR can count a request twice (it fails closed), and a task may be published twice. Tasks are already safe to run twice (ADR 0006).
- The transport overrides `Channel._connparams(asynchronous)`, a private kombu method. A kombu upgrade can change it. The tests pin the retry on each pool, so such an upgrade fails CI instead of passing silently.
- The test run names the `memory` transport as well as the `memory://` URL, because an explicit transport wins over the URL's scheme.

## Alternatives considered

- **`health_check_interval` alone.** A failed ping raises without a retry, so it does not help. Measured: the same failures.
- **`retry_on_timeout` in the broker's transport options.** kombu passes it to both pools. On the BRPOP connection, redis-py then reconnects inside the health check without kombu knowing, a second BRPOP goes out, and a popped message is thrown away. Measured: 4 published, 3 received, nothing left. It also retries connect timeouts, doubling the 5 second bound.
- **Rely on kombu's publish retry.** It recovers publishes and beat, but not the worker's unacked write.
