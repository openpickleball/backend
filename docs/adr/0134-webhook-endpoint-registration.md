# 0134. Partners register webhook endpoints, checked at registration

- Status: Accepted
- Amends: [ADR 0008](0008-public-identifiers.md) (prefix `W`, length 8, for a webhook endpoint)
- Amended by: [ADR 0135](0135-webhook-events-outbox.md) (#85: what each event holds and who gets it, and the lock on an endpoint)
- Amended by: [ADR 0136](0136-signed-webhook-delivery.md) (#86: how OPEN signs, and an endpoint that fails rests)
- Amended by: [ADR 0137](0137-failing-webhook-endpoints-are-turned-off.md) (#87: OPEN turns off an endpoint that keeps failing, and the API says so)
- Amended by: [ADR 0138](0138-webhook-test-events-in-the-sandbox.md) (#88: test events, and the partner's own machine as a URL, in a sandbox only)
- Date: 2026-12-13

This answers issue #84. Events (#85), signing and delivery (#86), automatic disabling (#87), and test events (#88) are separate.

## Context

Platforms keep ratings current through webhooks rather than polling. Each Partner Application needs to say where it wants events, which ones, and to share a secret with OPEN that proves an event came from OPEN.

The URL is chosen by someone outside OPEN, so it could point at a private network. The secret is what a partner trusts. Both make this security-sensitive.

## Decision

- **An app of its own.** `apps/webhooks` holds the `WebhookEndpoint`. It belongs to one Partner Application and has an OPEN Code with prefix `W` and 8 characters. A row id never shows.
- **Six partner operations** under `/api/v1/partner/webhooks`, each with the `webhooks:manage` scope: create, list, read, update, delete, and rotate the secret. An application reaches only its own endpoints. Another application's code, an unknown code, and a malformed code get the same 404, before a URL in the body is checked.
- **The URL check is the outbound client's** (`validate_destination`, ADR 0065), at creation and whenever the URL changes. Every refusal is one 422 (`webhook_url`) with one text. It never names the reason, the host, or an address, so the operation does not help map a network. The check is not trusted later: delivery resolves and checks again.
- **No fragment.** A URL with a `#fragment` is refused here, with the same answer. The shared client would accept it and never send it.
- **Name lookups are few.** A lookup holds a web worker until it ends, and production has two. So a create by an application already at its limit is refused before the lookup (the count is read again under the lock). A create or a URL change that is about to resolve a name also counts against a throttle per application: `API_WEBHOOK_URL_CHECK_THROTTLE_PER_MINUTE` (default 5) and `API_WEBHOOK_URL_CHECK_THROTTLE_PER_DAY` (default 50), a 429 past either. It is counted after the endpoint was found, so a code the caller does not own stays a 404 and costs nothing. A URL refused as written, and an IP address, need no lookup and are not counted.
- **No lock is held while a name resolves.** An update first finds the endpoint under its locks. If the URL is new, it lets them go, checks the URL, and takes them again to write.
- **The secret is encrypted, not hashed.** OPEN must sign with it, so it must read it. It is in the [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks) format for a symmetric secret: `whsec_` and 32 random bytes in standard base64, so existing libraries can read it. #86 decides how OPEN signs. The URL is encrypted too, because webhook URLs often hold a secret. The secret is in the answer to the create and to the rotation, and nowhere else.
- **Rotation has an overlap.** The old secret stays valid for `WEBHOOK_SECRET_OVERLAP_HOURS` (default 24; 0 ends it at once). `signing_secrets` gives one secret, or two during an overlap, and #86 signs with each. Only the secret the latest rotation replaced is kept, as for client secrets (ADR 0113).
- **A limit per application.** `WEBHOOK_ENDPOINTS_PER_APPLICATION` (default 5). An endpoint that is off counts. The next create is a 409, `webhook_endpoint_limit`.
- **The application's lock decides races.** Each change locks the Partner Application `FOR NO KEY UPDATE`, then the endpoint (`FOR NO KEY UPDATE` for an update or a rotation, `FOR UPDATE` for a delete, ADR 0135), and reads the application's approval and scope again. So two creates never pass the limit, and a suspension that commits first wins: the request gets the 401 its next one would.
- **One Audit Event per change**, with the application as actor: `webhook.create`, `webhook.update`, `webhook.delete`, and `webhook.secret_rotate`. They hold the events, whether the endpoint is on, whether the URL changed, and when the old secret ends. Never the URL or a secret. An update that changes nothing records none.
- **One source for the active flag.** `disabled_at` is set while the endpoint is off. The API shows `active` and `disabled_at`.

## Consequences

- A partner can set up before OPEN sends anything. The docs say plainly that nothing is sent yet.
- Anyone who holds both the database and `FIELD_ENCRYPTION_KEYS` can read the signing secrets. A hash would prevent that, but OPEN could not sign.
- One lookup can still hold a web worker for as long as the system resolver's timeout, which OPEN does not set. A lookup that outlasts gunicorn's worker timeout (the default, 30 seconds, since `gunicorn.conf.py` sets none) gets the worker killed and restarted, and its request fails. An application can start 5 lookups a minute, but the throttle uses fixed windows, so up to 10 can start close together across a window's edge. Several applications together can start more. Moving the check off the web workers would end this, at the cost of an endpoint that is not checked yet when the create answers.
- A refused URL is harder to debug, since the answer does not say why. The docs list the rules.
- An expired old secret stays on the row, encrypted and unused, until the next rotation or the delete.
- A lost answer to a create leaves an endpoint whose secret nobody has. The partner finds it in the list and rotates.
- A suspended or revoked application keeps its endpoints, but cannot reach them. #85 must send only to an approved application.
- Account deletion changes nothing: the application stays, so its endpoints do.
- Moderators have no admin page for endpoints until #87.
- The sandbox uses the same operations and the same URL rule. #88 decides how a sandbox reaches a partner's own machine.

## Alternatives not chosen

- **Say why a URL was refused.** Easier for partners, but it would tell a caller which internal names exist and where they point.
- **Check the URL only when sending.** A typo would show up as missing events days later.
- **Name endpoints by a random ID.** OPEN Codes already give an unguessable public identifier with one lookup rule (ADR 0008).
- **Hold the endpoint's lock during the check.** Simpler, but a slow nameserver would then block the application's other changes, a suspension included.
