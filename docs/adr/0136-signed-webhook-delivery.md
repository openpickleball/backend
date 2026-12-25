# 0136. Webhook events are signed, and Postgres says when one is due

- Status: Accepted
- Amends: [ADR 0135](0135-webhook-events-outbox.md) (an event has a state, its tries are recorded, and a lost queue message is found again)
- Amends: [ADR 0134](0134-webhook-endpoint-registration.md) (how OPEN signs, and an endpoint that fails rests)
- Amends: [ADR 0065](0065-outbound-http-client.md) (`request(read_body=False)` leaves the response body unread)
- Amended by: [ADR 0137](0137-failing-webhook-endpoints-are-turned-off.md) (#87: an endpoint that fails for days is turned off, and moderators see each try)
- Date: 2026-12-13

This answers issue #86. Turning off an endpoint that keeps failing, its email, and the admin log are #87's. Test events are #88's.

## Context

ADR 0135 stores an event with the change it tells about. Now OPEN has to send it. A partner must be able to check that it came from OPEN. A receiver that is down must not lose events, and one that is slow must not hold up everyone else. Production runs one worker process for every queue, ratings included, and has no budget for a second.

An event can hold a player's rating, and the player can remove the app at any time, also between two tries.

## Decision

### The signature

- The [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks) scheme for a shared secret, since the secrets already have its format (ADR 0134) and partners can use its libraries. The headers are `webhook-id` (the event ID), `webhook-timestamp` (Unix seconds of this try), and `webhook-signature`: `v1,` and the base64 HMAC-SHA256 of `{id}.{timestamp}.{body}`.
- During a rotation's overlap a request has one signature per secret, newest first. The URL and the secrets are read again for each try.
- The partner docs print Python code that checks a request. A test takes that code out of the page and runs it.

### Postgres says what is due

- The waits reach 12 hours. The broker hands a message that is not acknowledged within an hour to a worker again, so a Celery countdown would send an event several times. So the event's row says when it is due (`next_attempt_at`), and its `status` is `pending`, `delivered`, `failed`, or `expired`.
- A new event still has a queue message of its own, so it is usually sent within seconds. A beat task each minute queues what else is due: an event whose wait is over, one whose worker was killed, and one whose own message was lost (no try two minutes after the change). Its messages expire after 55 seconds, so a busy worker does not collect copies.
- The endpoints take turns in that task (the first due event of each, then the second), up to 200 for one endpoint and 1000 in all. Within a turn the application tried longest ago goes first (one never tried before all), then its endpoint tried longest ago. So neither a backlog nor a set of slow endpoints is always first.
- A new event counts as due whatever its time says, since the process that wrote it can have a clock a little ahead of the worker's.

### One try

- **Claim.** A short transaction locks the endpoint `FOR KEY SHARE` and then the event, and skips either if another transaction holds it. It runs `outbox.recheck_event`, and only then reads the body, the URL, and the secrets. It counts the try, writes a `WebhookDelivery`, and moves the due time 10 minutes ahead. That time is a lease: no other run sends the event before it ends. A running task is stopped after 90 seconds, so a lease only runs out when the worker was killed. That try is then marked `interrupted`, by the next claim or when the event expires.
- **Send.** No transaction and no lock is open. The request goes through the outbound client (ADR 0065).
- **Record.** A second short transaction locks the endpoint `FOR NO KEY UPDATE`, then the event, and stores the answer. If the endpoint or the event is gone, nothing is written again.
- The order of the locks is endpoint, event, deliveries, as in the delete of an endpoint. Neither lock on the endpoint conflicts with the one a rating replay holds, so a replay delays no try and waits for none.

### What an answer means

- A 2xx is a success. The status and headers are the answer, and the body is never read. Reading it would let a long or slow body turn a success into an error, and the event would be sent again.
- A 5xx, a 408, 425, or 429, a timeout, a TLS or connection error, and a name that does not resolve are tried again.
- Every other 4xx, a redirect, and a URL the outbound client refuses end the event. The same request would get the same answer.
- There are 8 tries (`WEBHOOK_MAX_ATTEMPTS`, 1 to 10). The waits are 1, 3, 9, 27, 81, and 243 minutes, then 12 hours, plus up to a quarter more at random: 18 to 23 hours in all. A `Retry-After` can make a wait longer, up to 12 hours.
- An event 72 hours old is marked `expired` and not sent. A late rating change says little, and the API has the current rating.
- Events from before this release are marked `expired` by a migration. Partners were told that nothing is sent yet, and a first release must not flood them.

### One slow receiver does not hold the worker

- A try takes 15 seconds at most, plus the name lookup.
- An application gets no new try once its tries that ended in the last minute, to all its endpoints, took 30 seconds together. A share for each endpoint would give an application with five of them the whole worker. A try counts from its end, so a long one is not forgotten too early.
- After a failure of the kind that is tried again, the event's last try included, the endpoint rests for 1 minute, then 2, up to 30. A `Retry-After` can make a rest an hour. Its events wait and use up no try. Any useful answer ends the count. A new URL, or turning the endpoint on, ends the rest at once. An answer from a URL the application replaced meanwhile does not rest the new one.

### The record of a try

- `WebhookDelivery` holds the event, the endpoint, the number of the try, when it started, how long it took, and the status code or the kind of error. It never holds a body, a URL, a secret, a signature, or any text from the receiver.
- It goes with its event: in the daily sweep, with the endpoint, and at Account deletion. When the check before sending drops the event, the tries stay without it, so that #87's moderators can see why an endpoint failed. They then lead to no player or match, and the sweep deletes them after 30 days.

## Consequences

- An event can arrive twice, when a worker is killed after the request and before the record, or when a receiver answers too late. Both have the same ID. The docs tell partners to skip an ID they handled.
- Events can arrive out of order.
- A player can remove an app in the moment between the claim and the request. The application was allowed to have the event when it was checked, so this is accepted.
- An event of a receiver that is down for three days is lost. Partners read the API then.
- The time limit is per application. Two or more slow applications together can still fill the worker's minute. Every other event is then late, and the retries share the delay in turns.
- The endpoints take turns only in the beat task. The message of a new event waits behind every message before it, so an event can be late by minutes, but not for good. In a test with one worker, one application had five endpoints that took 4 seconds each and 80 events waiting. Together they got 8 tries a minute. Another application's new events arrived after 83 seconds (median), 113 at most, and four retries came 114 to 118 seconds after their 500, where 60 to 135 is usual. With no slow receiver the median was under 10 seconds in a burst of 15 matches. A worker of its own for webhooks would end this, once there is a budget for it.
- A slow receiver can delay a rating or email task on the one worker by one try, 15 seconds and a name lookup.
- A worker killed in the middle of a try delays that one event by 10 minutes.
- The minute's beat task is dropped while a long task holds the worker. The next run finds the same events.
- While a deploy replaces the old release, and after a rollback to it, the old code does not know the record of the tries. Its delete of an event or an endpoint that has tries is refused by the foreign key, an Account deletion included, until the new release runs. The deletion changes nothing and can be tried again then (`docs/runbook.md`, "Roll back a deploy").
- The new columns have database defaults, because the release that is being replaced still writes events while the migration has run.

## Alternatives not chosen

- **Celery's own retries.** See above: the broker would send a message that waits more than an hour again, and a restart of the broker would lose it.
- **Hold the event's lock during the request.** It needs no lease, but a slow receiver would block an Account deletion and the delete of its endpoint.
- **Sign with a header of OPEN's own.** It is as safe, but every partner would have to write the check.
- **Follow redirects.** Each hop is a new destination to check, and a partner can register the final URL.
- **Keep the first bytes of an error answer.** It would help partners debug, but the text can hold anything, player data included.
