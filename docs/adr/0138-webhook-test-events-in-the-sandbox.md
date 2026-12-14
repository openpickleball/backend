# 0138. Webhook test events exist only in the sandbox, which may reach the partner's machine

- Status: Accepted
- Amends: [ADR 0065](0065-outbound-http-client.md) (one plain http destination, for webhooks in a sandbox only)
- Amends: [ADR 0114](0114-where-the-partner-sandbox-runs.md) (the sandbox runs beat, knows the partner's machine, and sends test events)
- Amends: [ADR 0134](0134-webhook-endpoint-registration.md) (a seventh operation, and one more URL a sandbox accepts)
- Amends: [ADR 0135](0135-webhook-events-outbox.md) (an event can be a test event, which names no player and no match)
- Date: 2026-12-13

This answers issue #88.

## Context

A partner who builds a receiver wants to see an event of each type arrive. Without help it must change a rating or a match first, which is slow in the sandbox and wrong in production.

The sandbox runs in Docker on the partner's own machine (ADR 0114), and the receiver under test usually runs beside it. The outbound client refuses that: it takes only https, only port 443, and only public addresses (ADR 0065). Those rules keep a URL from a partner away from OPEN's own network, so an exception must not be able to reach production.

The sandbox also had no beat, so a failed event was never sent again there.

## Decision

### The operation

- `POST /api/v1/partner/webhooks/{code}/test` with a `type` queues one Webhook Test Event for one of the caller's own endpoints, and answers 202 with the event's ID.
- It works only in a sandbox: `OPEN_SANDBOX` and DEBUG both on (`in_sandbox()`). Settings already refuse to start with `OPEN_SANDBOX` on and DEBUG off. Everywhere else a valid request gets the 404 of an unknown code, whatever the application and the code, and nothing is written. `is_sandbox` on the application is not read.
- It is in the OpenAPI document of every deployment, and its description says where it works. The document is one for all, and the sandbox's Try it out and generated clients need it.
- The rules are those of a real event. The endpoint must be on (409 `webhook_endpoint_off`) and have asked for the type (409 `webhook_event_not_chosen`). The data scopes are not needed, since nothing in it is real.
- No Audit Event: nothing about the endpoint changes, and the delivery log has each try.

### The event

- It is a `WebhookEvent` row with `is_test`, and takes the usual path: signed, sent, tried again, logged, and counted toward a rest, toward turning the endpoint off, and in the application's 30 seconds of sending a minute (ADR 0136). A partner sees what production does, and the delivery code has no special case.
- The body has a top-level `"test": true`. A real event never has the field, so its body does not change and the payload version stays 1.
- The functions that build a real event's data build its data too, from records that are never saved. Its OPEN Codes have the right shape and a wrong check character, so no record can have them.
- A database constraint lets a test event name no player and no match, and keeps the rules for the others. The check before each try drops a test event outside a sandbox.

### The partner's machine

- `http://host.docker.internal:<port>` is taken when all of this is so: the deployment is a sandbox, the caller passes `allow_sandbox_receiver=True`, the host is exactly that name, and the port is given and is 1024 to 65535.
- The name must resolve to private IPv4 addresses only (RFC 1918). Loopback, link-local and metadata addresses, public addresses, and every IPv6 address are refused. IPv6 is not asked for: Docker's private IPv6 range also holds a cloud metadata address.
- All of it is checked at registration and again at each send. The other rules of the client stay: no redirect, no proxy, the time limits, and no URL in a log line.
- Only webhooks pass the opt-in. Web push and the Organizer checks refuse the URL in a sandbox too.
- The host, the ports, and the addresses are constants in the code. No setting names them, so no wrong setting can widen them.
- Plain http, since no public authority gives a certificate for that name. The request does not leave the partner's machine, and it is signed as always.

### The sandbox's services

- `sandbox/compose.yaml` runs one beat, as production does.
- It maps `host.docker.internal` to the machine for `web` and `worker`. Docker Desktop has the name already. Docker Engine on Linux does not.

## Consequences

- With Docker Engine on Linux, a receiver that listens on `127.0.0.1` gets nothing. It must listen on Docker's bridge address or on all addresses (`docs/partners/sandbox.md`).
- A Docker that gives the machine an address outside RFC 1918 does not work. The partner can use a tunnel with a public https URL.
- In the sandbox, an application can send requests to any service on the partner's machine that listens on such an address and a port from 1024. The partner runs both, and the answer's body is never read.
- The scheduled tasks of production now run in the sandbox too.
- A hosted sandbox (ADR 0114) must decide this again. There, `host.docker.internal` would be OPEN's own machine.

## Alternatives not chosen

- **Test events in production.** They would let an application send made-up ratings with OPEN's real signature, and a receiver that ignores `test` would store them.
- **A setting for allowed hosts.** One wrong value in production would open OPEN's own network.
- **Any private address in a sandbox.** It would also open the database, the cache, and the partner's network, for no use.
- **A private certificate authority for https.** Every partner would have to set it up, and the client would need a setting that says whom to trust.
- **Only a tunnel with a public URL.** It works, but it needs an account with a third party for a first test.
- **A separate sender for test events.** It could differ from the real one, and then a test would prove little.
