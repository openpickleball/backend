# Webhook endpoints

A webhook endpoint is an https URL on your server where you want to hear from OPEN (#84, ADR 0134).

**OPEN does not send events yet.** You can register endpoints, choose events, and rotate secrets now. Nothing arrives at your URL until a later release. Keep reading ratings and matches through the API until then.

This page is the source for the partner docs page (#184).

## What you need

An access token with the `webhooks:manage` scope. Both Scope Sets hold it, so a read-only application can manage its webhooks too. A player's token from Log in with OPEN never works here.

| Operation | Request |
| --- | --- |
| `create_webhook_endpoint` | `POST /api/v1/partner/webhooks` |
| `list_webhook_endpoints` | `GET /api/v1/partner/webhooks` |
| `get_webhook_endpoint` | `GET /api/v1/partner/webhooks/{code}` |
| `update_webhook_endpoint` | `PATCH /api/v1/partner/webhooks/{code}` |
| `delete_webhook_endpoint` | `DELETE /api/v1/partner/webhooks/{code}` |
| `rotate_webhook_secret` | `POST /api/v1/partner/webhooks/{code}/rotate-secret` |

You see and change only your own application's endpoints. Any other code gets a 404.

## Register an endpoint

Put your own URL in place of `https://hooks.example.com/open`. That name is made up and does not resolve, so OPEN refuses it with a 422.

```bash
curl -X POST https://api.openpb.org/api/v1/partner/webhooks \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"url": "https://hooks.example.com/open", "events": ["match.confirmed", "rating.updated"]}'
```

The answer is a 201 with the endpoint and its signing `secret` (the values here are made up):

```json
{
  "code": "W-476B-Y0QJ",
  "url": "https://hooks.example.com/open",
  "events": ["rating.updated", "match.confirmed"],
  "active": true,
  "created_at": "2026-12-13T09:00:00.000Z",
  "disabled_at": null,
  "previous_secret_expires_at": null,
  "secret": "whsec_..."
}
```

The secret is in the [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks) format for a shared secret: `whsec_`, then 32 random bytes in standard base64, which can hold `+`, `/`, and `=`. How OPEN will sign events is not set yet. This page will say when it is.

Store the secret at once. OPEN shows it only in this answer and never again. If you lose the answer, do not send the request again, since that registers a second endpoint. Find the endpoint in the list and rotate its secret.

An application may keep 5 endpoints by default. One that is turned off counts too. The next one gets a 409 with code `webhook_endpoint_limit`.

## The URL

- It must use https, on port 443.
- It must have no user name or password.
- It must have no `#fragment`. A fragment is never sent to a server.
- It must be at most 2048 characters.
- It must have no spaces, line breaks, or backslashes.
- Its path and query must be plain ASCII. Percent-encode everything else, so `é` is `%C3%A9`. Each `%` must be followed by two hex digits.
- Its host should be a host name: letters, digits, and hyphens, in parts split by dots, with no dot at the end and no underscore. A part must not start or end with a hyphen. An international name is accepted too. OPEN converts it to its `xn--` form for the lookup, and stores and returns it as you typed it.
- A host name must resolve in public DNS, and only to public addresses.
- An IP address is accepted if it is public and written in its usual form, but a host name is recommended.

Any other URL gets a 422 on `body.url` with code `webhook_url`. The answer never says which rule refused it. OPEN checks the URL when you register it and when you change it. It will check again each time it sends.

OPEN looks up a host name each time it checks a URL. So registering endpoints and changing their URLs has a lower limit of its own: 5 a minute and 50 a day for your application by default. Past it you get a 429 with code `throttled` and a `Retry-After` header. A URL refused as written, such as one with `http://`, does not count. Neither does an IP address, which needs no lookup.

## Events

Name at least one, each once. OPEN stores and returns them in this order.

| Event | What it will be for |
| --- | --- |
| `rating.updated` | A player's rating changed. |
| `match.confirmed` | A match was confirmed. |
| `match.updated` | A match was corrected. |
| `match.deleted` | A match was voided. |

What each event holds, and which players and matches it covers, is not set yet. This page will say when it is.

## Change, turn off, or delete an endpoint

Send a `PATCH` with only what changes: `url`, `events`, or `active`. `events` replaces the whole list. A null is refused.

Set `active` to false to turn the endpoint off, and to true to turn it on again. `disabled_at` says when it was turned off.

A new URL keeps the signing secret. If the old receiver should not have it, rotate the secret too.

A delete removes the endpoint with its URL and secrets. It cannot be undone.

## Rotate the secret

`rotate_webhook_secret` answers with the endpoint and a new `secret`, once. The old secret stays valid until `previous_secret_expires_at`, 24 hours later by default. Once OPEN sends events, each one during that time will be signed with both secrets, so you can switch without dropping any:

1. Rotate, and store the new secret.
2. Deploy the new secret to your receiver before the old one ends.

Only one old secret is kept. If you rotate again during that time, the secret you just replaced becomes the old one, and the one before it ends at once.

If you lose the answer to a rotation, your receiver still has the old secret, which works until `previous_secret_expires_at`. Do not rotate again right away: that ends the old secret at once, and your receiver cannot check events until it has the newest one. Choose one of these before the old secret ends:

- **No gap:** register a second endpoint with the same URL and events, and store its secret. Make your receiver accept either secret, then delete the first endpoint. While both exist, an event may reach you twice.
- **Short gap:** rotate again, and give your receiver the new secret at once.

If a secret leaked, rotate twice, then use the secret from the second answer. The leaked one ends at the second rotation.
