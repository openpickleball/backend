# Webhook endpoints

A webhook endpoint is an https URL on your server where you want to hear from OPEN (#84, ADR 0134).

**OPEN does not send events yet.** You can register endpoints, choose events, rotate secrets, and build your receiver from the formats below. Nothing arrives at your URL until a later release. Keep reading ratings and matches through the API until then.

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

| Event | What it will tell you |
| --- | --- |
| `rating.updated` | A linked player's singles or doubles rating changed. |
| `match.confirmed` | A match you submitted was confirmed. |
| `match.updated` | A match you submitted was corrected. |
| `match.deleted` | A match you submitted was voided. |

None of these is sent yet. The rules and formats here are what OPEN will send (ADR 0135).

### Which events you get

An event never tells you more than you can read through the API.

- **Every event:** your application is approved and holds `webhooks:manage`, and the endpoint is on and asked for the event.
- **`rating.updated`:** your application holds `ratings:read` and has a confirmed link to the player. The player linked your app through Log in with OPEN, or an Organizer that owns or granted your application confirmed the link. An Organizer's link counts as long as that Organizer still owns or grants your application, as in the rating reads. If another player links the same platform player ID to their own Account through Log in with OPEN, the Organizer's link for that ID no longer counts. OPEN must also share the player with partners, as in the rating reads. A player with no link to your app is never in your events. Players aged 13 to 17 are included, as in the rating reads.
- **Match events:** your application holds `matches:read`, submitted the match, and can still read it. A link to one of its players gives you no match events. Neither does a match the players reported themselves that your submission confirmed (the 200 answer). It stays the players' match, and you cannot read it later.

OPEN will check this again just before it sends. If a player removes your app or deletes their Account, or your application is suspended, the events that were waiting are dropped. If you can no longer read the match behind a waiting `rating.updated`, you still get the event, with `match` null, as long as your application still has a link to the player that counts. If your only link was confirmed by an Organizer that removed its grant, that link no longer counts, and the event is dropped.

Your own changes send events too. If you void a match through the API, you get its `match.deleted`.

### The format

Every event is a JSON object with the same five fields:

| Field | What it holds |
| --- | --- |
| `id` | The event's ID, a UUID. If you have two endpoints, both copies have the same ID. Use it to skip an event you already handled. |
| `type` | One of the four events. |
| `version` | The format's version, now `1`. A new field can appear without a new version, so ignore fields you do not know. |
| `created_at` | When the change happened, in UTC. Times have the format of the rest of the API: milliseconds and a `Z`. The fraction is left out when it is zero, so parse them as ISO 8601. |
| `data` | The fields below, by `type`. |

Events can arrive late, twice, or out of order. Compare `updated_at` with what you stored, or read the rating or match again through the API.

### `rating.updated`

```json
{
  "id": "0b8f1c52-6a53-4c0e-9d0a-3f6f1d1b7a11",
  "type": "rating.updated",
  "version": 1,
  "created_at": "2026-12-13T09:00:00.000Z",
  "data": {
    "player": "P-Z06Z-RMX0",
    "rating_format": "singles",
    "old_rating": 3.5,
    "old_reliability": 41.0,
    "rating": 3.56,
    "reliability": 43.5,
    "reliability_level": "building",
    "imported_reliability": null,
    "provisional": true,
    "established": false,
    "official": true,
    "demonstration": true,
    "spec_version": "1.0.0rc1",
    "updated_at": "2026-12-13T09:00:00.000Z",
    "match": null
  }
}
```

The values here are made up. The names mean the same as in the partner rating reads. Three are only here:

- `old_rating` and `old_reliability` are the values before the change. Both are null for a first rating.
- `match` is the OPEN Code of the match behind the change, only if you submitted that match and can read it. It is null for any other match, one the players reported and your submission confirmed included. It is also null when OPEN recalculated every rating, since no one match is behind that.

Always show the reliability next to the rating, the old one included. Every rating is a demonstration rating for now, so `demonstration` is always true.

A recalculation can remove a rating, for example after a player's only match is voided. Then `rating`, `reliability`, `reliability_level`, `imported_reliability`, `provisional`, and `established` are null, and the old pair is set. Stop showing that rating.

You get an event only when one of the rating's values, its labels, or `spec_version` changed. Only `singles` and `doubles` are sent.

### Match events

`match.confirmed` and `match.deleted` hold three fields:

```json
{
  "id": "5d0a2c0e-2f0b-4f0c-8c8e-0c9a1b7e4d22",
  "type": "match.confirmed",
  "version": 1,
  "created_at": "2026-12-13T09:00:00.000Z",
  "data": {
    "match": "M-7XK2-M9D3-T6QZ",
    "external_id": "made-up-match-17",
    "status": "confirmed"
  }
}
```

| Field | What it holds |
| --- | --- |
| `match` | The match's OPEN Code. Read the match with it for its players and scores. |
| `external_id` | Your own ID for the match. |
| `status` | The match's status after the change. It is `voided` in `match.deleted`. |

A confirmed match can be on hold as a possible duplicate, and then it does not count yet. The event does not say so. Read the match and check `held`.

`match.confirmed` can come more than once for one match, for example after a dispute ends and the match is confirmed again.

A match recorded as `pending` sends no `match.confirmed` until it is confirmed.

No event tells you that a match is disputed, or that a hold on it began or ended. Read the match to see its `status` and `held`.

`match.deleted` comes whoever voided the match: you, its Organizer, a moderator, or OPEN when it expired. It does not say who or why.

`match.updated` is about the old match, which is now voided. It adds two fields:

| Field | What it holds |
| --- | --- |
| `correction` | The OPEN Code of the match that replaces it. An Organizer's correction of your match stays yours, so you can read it. It is null if your application did not submit the new match. |
| `correction_status` | The new match's status, or null when `correction` is null. |

A correction sends only `match.updated`, with no `match.deleted` and no `match.confirmed`. If the new match is `pending`, `match.confirmed` comes for it when it is confirmed. That is always so when you correct a disputed match that has no Event.

### How long OPEN keeps an event

OPEN deletes an event about 30 days after the change. Deleting an endpoint deletes the events waiting for it.

## Change, turn off, or delete an endpoint

Send a `PATCH` with only what changes: `url`, `events`, or `active`. `events` replaces the whole list. A null is refused.

Set `active` to false to turn the endpoint off, and to true to turn it on again. `disabled_at` says when it was turned off.

A new URL keeps the signing secret. If the old receiver should not have it, rotate the secret too.

A delete removes the endpoint with its URL, its secrets, and the events waiting for it. It cannot be undone.

## Rotate the secret

`rotate_webhook_secret` answers with the endpoint and a new `secret`, once. The old secret stays valid until `previous_secret_expires_at`, 24 hours later by default. Once OPEN sends events, each one during that time will be signed with both secrets, so you can switch without dropping any:

1. Rotate, and store the new secret.
2. Deploy the new secret to your receiver before the old one ends.

Only one old secret is kept. If you rotate again during that time, the secret you just replaced becomes the old one, and the one before it ends at once.

If you lose the answer to a rotation, your receiver still has the old secret, which works until `previous_secret_expires_at`. Do not rotate again right away: that ends the old secret at once, and your receiver cannot check events until it has the newest one. Choose one of these before the old secret ends:

- **No gap:** register a second endpoint with the same URL and events, and store its secret. Make your receiver accept either secret, then delete the first endpoint. While both exist, an event may reach you twice.
- **Short gap:** rotate again, and give your receiver the new secret at once.

If a secret leaked, rotate twice, then use the secret from the second answer. The leaked one ends at the second rotation.
