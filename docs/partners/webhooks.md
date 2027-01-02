# Webhook endpoints

A webhook endpoint is an https URL on your server where OPEN tells you about a change (#84, ADR 0134). OPEN sends each event as a signed `POST` with a JSON body, and tries again for about a day if your server does not answer (#86, ADR 0136).

Your receiver needs to do four things:

1. [Check the signature](#check-the-signature), and refuse anything that fails.
2. Skip an event whose `webhook-id` you already handled. The same event can arrive twice.
3. [Answer with a 2xx](#how-to-answer) within 5 seconds, and do slow work after that.
4. Treat an event as a hint, not as your only source. Events can be lost if your server is down for long. Read the rating or match through the API when it matters.

This page is the source for the partner docs page (#184).

## What you need

An access token with the `webhooks:manage` scope. The `read_only` and `submitter` Scope Sets hold it, so a read-only application can manage its webhooks too. The `results_only` set does not, so read your matches through the API instead. If a moderator narrows your application to it, your webhook endpoints get no events, and you can no longer change or delete them. A player's token from Log in with OPEN never works here.

| Operation | Request |
| --- | --- |
| `create_webhook_endpoint` | `POST /api/v1/partner/webhooks` |
| `list_webhook_endpoints` | `GET /api/v1/partner/webhooks` |
| `get_webhook_endpoint` | `GET /api/v1/partner/webhooks/{code}` |
| `update_webhook_endpoint` | `PATCH /api/v1/partner/webhooks/{code}` |
| `delete_webhook_endpoint` | `DELETE /api/v1/partner/webhooks/{code}` |
| `rotate_webhook_secret` | `POST /api/v1/partner/webhooks/{code}/rotate-secret` |
| `send_webhook_test_event` | `POST /api/v1/partner/webhooks/{code}/test`, [in the sandbox only](#test-your-receiver-in-the-sandbox) |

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
  "disabled_by_open": false,
  "previous_secret_expires_at": null,
  "secret": "whsec_..."
}
```

The secret is in the [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks) format for a shared secret: `whsec_`, then 32 random bytes in standard base64, which can hold `+`, `/`, and `=`. You use it to [check the signature](#check-the-signature) of each event.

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

In [your own sandbox](#test-your-receiver-in-the-sandbox), one URL that breaks these rules is accepted too: your own machine.

Any other URL gets a 422 on `body.url` with code `webhook_url`. The answer never says which rule refused it. OPEN checks the URL when you register it and when you change it. It checks again each time it sends. If the name then leads to an address that is not public, OPEN sends nothing and does not try that event again.

OPEN looks up a host name each time it checks a URL. So registering endpoints and changing their URLs has a lower limit of its own: 5 a minute and 50 a day for your application by default. Past it you get a 429 with code `throttled` and a `Retry-After` header. A URL refused as written, such as one with `http://`, does not count. Neither does an IP address, which needs no lookup.

## Events

Name at least one, each once. OPEN stores and returns them in this order.

| Event | What it tells you |
| --- | --- |
| `rating.updated` | A linked player's singles or doubles rating changed. |
| `match.confirmed` | A match you submitted was confirmed. |
| `match.updated` | A match you submitted was corrected. |
| `match.deleted` | A match you submitted was voided. |

### Which events you get

An event never tells you more than you can read through the API.

- **Every event:** your application is approved and holds `webhooks:manage`, and the endpoint is on and asked for the event.
- **`rating.updated`:** your application holds `ratings:read` and has a confirmed link to the player. The player linked your app through Log in with OPEN, or an Organizer that owns or granted your application confirmed the link. An Organizer's link counts as long as that Organizer still owns or grants your application, as in the rating reads. If another player links the same platform player ID to their own Account through Log in with OPEN, the Organizer's link for that ID no longer counts. OPEN must also share the player with partners, as in the rating reads. A player with no link to your app is never in your events. Players aged 13 to 17 are included, as in the rating reads.
- **Match events:** your application holds `matches:read`, submitted the match, and can still read it. A link to one of its players gives you no match events. Neither does a match the players reported themselves that an earlier submission of yours confirmed (the 200 answer). It stays the players' match, and you cannot read it later.

OPEN checks this again just before each try. If a player removes your app or deletes their Account, the `rating.updated` events about them that were waiting are dropped. Your match events still come, since they need no link to a player. If your application is suspended, every waiting event is dropped at its next try. If you can no longer read the match behind a waiting `rating.updated`, you still get the event, with `match` null, as long as your application still has a link to the player that counts. If your only link was confirmed by an Organizer that removed its grant, that link no longer counts, and the event is dropped.

Your own changes send events too. If you void a match through the API, you get its `match.deleted`.

### The format

Every event is a JSON object with the same five fields. A test event has one more:

| Field | What it holds |
| --- | --- |
| `id` | The event's ID, a UUID. If you have two endpoints, both copies have the same ID. Use it to skip an event you already handled. |
| `type` | One of the four events. |
| `version` | The format's version, now `2`. A new field can appear without a new version, so ignore fields you do not know. A change that breaks a payload gets a new version ([What OPEN promises](#what-open-promises)). |
| `created_at` | When the change happened, in UTC. For a test event, when you asked for it. Times have the format of the rest of the API: milliseconds and a `Z`. The fraction is left out when it is zero, so parse them as ISO 8601. |
| `data` | The fields below, by `type`. |
| `test` | Always `true`, and only in a [test event](#test-your-receiver-in-the-sandbox) from your own sandbox. A real event never has it. |

Events can arrive late, twice, or out of order, since a failed one is sent again later. Compare `updated_at` with what you stored, or read the rating or match again through the API.

### `rating.updated`

```json
{
  "id": "0b8f1c52-6a53-4c0e-9d0a-3f6f1d1b7a11",
  "type": "rating.updated",
  "version": 2,
  "created_at": "2026-12-13T09:00:00.000Z",
  "data": {
    "player": "P-Z06Z-RMX0",
    "rating_format": "singles",
    "old_rating": 3.0,
    "old_reliability": 41.0,
    "rating": 3.14,
    "reliability": 43.5,
    "reliability_level": "building",
    "provisional": true,
    "established": false,
    "official": true,
    "demonstration": true,
    "spec_version": "pilot-1",
    "updated_at": "2026-12-13T09:00:00.000Z",
    "match": null
  }
}
```

The values here are made up. The names mean the same as in the partner rating reads. Three are only here:

- `old_rating` and `old_reliability` are the values before the change. Both are null for a first rating. If only `old_rating` is null, OPEN has changed the scale of its ratings since the last one (a new parameter set). The old number is on the other scale, so do not compare a rating you stored before with the new one. Reliability has the same scale as before, so `old_reliability` is still sent.
- `match` is the OPEN Code of the match behind the change, only if you submitted that match and can read it. It is null for any other match, one the players reported and your submission confirmed included. It is also null when OPEN recalculated every rating, since no one match is behind that.

`spec_version` names the [pilot spec](https://github.com/openpickleball/rating-spec/tree/main/pilot) behind the rating, which is not an official OPEN rating spec.

`rating` and `old_rating` are never below 2.0. OPEN compresses a rating below 2.5, so it stays at 2.0 or above. Players keep their order, but a gap or a change below 2.5 looks smaller than it is. So do not work out a chance to win, or how far apart two players are, from ratings below 2.5. The partner rating reads send the same numbers. The engine's documents explain [the shown rating](https://github.com/openpickleball/engine/blob/v1.2.0/docs/model.md#the-shown-rating).

Always show the reliability next to the rating, the old one included. `demonstration` is true while no OPEN rating is live, so it is always true today: the rating is not final and can change. It becomes false once OPEN ratings are live.

A recalculation can remove a rating, for example after a player's only match is voided. Then `rating`, `reliability`, `reliability_level`, `provisional`, and `established` are null, and the old pair is set. Stop showing that rating.

You get an event only when `rating` (as OPEN sends it), `reliability`, `provisional`, `established`, or `spec_version` changed, or when the rating is new or removed. Only `singles` and `doubles` are sent.

### Match events

`match.confirmed` and `match.deleted` hold three fields:

```json
{
  "id": "5d0a2c0e-2f0b-4f0c-8c8e-0c9a1b7e4d22",
  "type": "match.confirmed",
  "version": 2,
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

### What OPEN promises

Webhook events are in the partner contract. The [versioning and deprecation policy](../adr/0121-partner-api-versioning-and-deprecation.md) says when the promise starts and what counts as a breaking change.

- **In the promise:** the names of the events, the fields of each payload with their types and meanings, and the headers and the signature.
- **A change that breaks a payload** raises `version`, and OPEN keeps sending the old version for at least six months.
- **A breaking change to an event name, a header, or the signature** gets the same six months' notice.
- **A security or privacy fix** can come sooner.
- **Not in the promise:** the retry times, how long OPEN waits for an answer, the request limits, and how many endpoints an application may keep. They can change.
- **A new scale for the ratings** changes the numbers, not the contract.

## Check the signature

Anyone can send a `POST` to your URL. The signature shows that a request came from OPEN and that nobody changed it. OPEN signs the [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks) way with a shared secret, so you can use one of its libraries instead of the code below.

Each request has these headers:

| Header | What it holds |
| --- | --- |
| `webhook-id` | The event's ID, the same as `id` in the body. It stays the same each time OPEN sends the event. |
| `webhook-timestamp` | When OPEN sent this request, in whole seconds since 1970 (Unix time). Each try has its own. |
| `webhook-signature` | One or more signatures with a space between them. Each is `v1,` and a base64 HMAC-SHA256. |
| `content-type` | `application/json` |
| `user-agent` | `OPEN-webhooks` |

OPEN makes a signature from the ID, the timestamp, and the body, with a dot between them: `{webhook-id}.{webhook-timestamp}.{body}`. The key is the part of your secret after `whsec_`, decoded from base64.

This Python code checks a request. `headers` must ignore the case of names, as it does in most web frameworks. `body` is the raw bytes you received. Do not parse the JSON and write it again first, since that can change the bytes.

```python
import base64
import hashlib
import hmac
import json
import time

TOLERANCE_SECONDS = 5 * 60


def verify(secret, headers, body):
    """Return the event, or raise ValueError if it is not from OPEN."""
    event_id = headers.get("webhook-id", "")
    timestamp = headers.get("webhook-timestamp", "")
    signatures = headers.get("webhook-signature", "")

    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed = f"{event_id}.{timestamp}.".encode() + body
    digest = hmac.new(key, signed, hashlib.sha256).digest()
    expected = "v1," + base64.b64encode(digest).decode()

    # During a rotation there are two signatures. One match is enough.
    # compare_digest takes the same time wherever the values differ.
    if not any(
        hmac.compare_digest(expected.encode(), given.encode())
        for given in signatures.split(" ")
    ):
        raise ValueError("No signature matches.")

    # Read the timestamp only now: the signature shows that OPEN wrote it.
    # An old request someone recorded and sends again fails here.
    if abs(time.time() - int(timestamp)) > TOLERANCE_SECONDS:
        raise ValueError("The timestamp is too far from now.")
    return json.loads(body)
```

Then skip what you already handled. Store the event's ID and your own change in one database transaction:

```python
def receive(secret, headers, body, database):
    event = verify(secret, headers, body)
    with database.transaction():
        # A table with a unique event_id. False when the ID is there already.
        if database.remember_event(event["id"]):
            apply_event(event)
```

Keep the IDs for at least a week. The timestamp check stops an old request, and the ID check stops a new copy of one you handled. You need both.

## Test your receiver in the sandbox

In the [partner sandbox](sandbox.md), the OPEN backend on your own machine, you can ask for an event of any type at any time. OPEN signs it, sends it, tries it again, and turns off a failing endpoint as it does for a real event.

1. Start the sandbox and get a token with the `webhooks:manage` scope ([The partner sandbox](sandbox.md)).
2. Register your receiver. The sandbox runs in Docker, so it calls your machine `host.docker.internal`:

   ```bash
   curl -X POST http://localhost:8000/api/v1/partner/webhooks \
     -H "Authorization: Bearer $TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"url": "http://host.docker.internal:9000/open", "events": ["rating.updated", "match.confirmed", "match.updated", "match.deleted"]}'
   ```

   Keep the `code` and the `secret` from the answer.
3. Start your receiver, or the small one below. "Receive webhooks" in [The partner sandbox](sandbox.md#receive-webhooks) says which address it must listen on.
4. Ask for an event. Put the endpoint's `code` in place of `<code>`:

   ```bash
   curl -X POST http://localhost:8000/api/v1/partner/webhooks/<code>/test \
     -H "Authorization: Bearer $TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"type": "match.confirmed"}'
   ```

The answer is a 202 with the event's `id`, its `type`, and `created_at`. OPEN does not wait for the delivery, so the event can arrive before the answer.

This receiver needs only Python. It listens on port 9000, on the address you give it, or on `127.0.0.1` if you give none. Save the `verify` code from [Check the signature](#check-the-signature) as `receiver.py`, and add this below it:

```python
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

SECRET = os.environ["WEBHOOK_SECRET"]
ADDRESS = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["content-length"]))
        try:
            event = verify(SECRET, self.headers, body)
        except ValueError as error:
            print("Refused:", error, flush=True)
            # Not a 4xx: OPEN would give up on the event. After a 500 it
            # sends the event again, when you may have fixed the secret.
            self.send_response(500)
        else:
            print("Verified:", event["type"], event["id"], event["data"], flush=True)
            self.send_response(204)
        self.end_headers()


HTTPServer((ADDRESS, 9000), Receiver).serve_forever()
```

Start it with the endpoint's secret. With Docker Desktop (on Windows, use a shell such as WSL or Git Bash):

```bash
WEBHOOK_SECRET='<secret>' python3 receiver.py
```

With Docker Engine on Linux, add the address to listen on, usually `172.17.0.1` ([how to find yours](sandbox.md#receive-webhooks)):

```bash
WEBHOOK_SECRET='<secret>' python3 receiver.py 172.17.0.1
```

Things to know:

- **Only in a sandbox you run yourself.** Everywhere else, production included, the operation answers 404 for every code.
- **The data is made up.** A test event has the same fields as a real one, and also `"test": true`. Its OPEN Codes, such as `P-TEST-TEST`, belong to no record. An operation with the code in its path, such as `GET /api/v1/partner/matches/{code}`, answers 404. A ratings lookup (`GET /api/v1/partner/ratings`) answers 200, with `found` false for that player.
- **The endpoint must be ready for a real event.** If it is off you get a 409 with code `webhook_endpoint_off`, and if it did not ask for the type, a 409 with code `webhook_event_not_chosen`. You need no link to a player, no match, and no scope but `webhooks:manage`.
- **Each request makes a new event** with its own ID, for that one endpoint.
- **To see a retry,** answer with a 500, or stop your receiver, then ask for an event. OPEN sends it again after about one to two minutes.
- **After several failures in a row the endpoint rests longer,** up to 30 minutes, and a new test event waits for that too. To go on at once, turn the endpoint off and on again (`active` false, then true), or give it a new URL ([How to answer](#how-to-answer)). That ends only the rest: an event that already failed still waits until its own next try is due.

## How to answer

Answer with any 2xx status as soon as you have stored the event. OPEN reads only the status and one header, `Retry-After`. It never reads the body.

| Your answer | What OPEN does |
| --- | --- |
| Any 2xx | The event is done. |
| Any 5xx, or 408, 425, or 429 | Sends it again later. |
| No answer, a broken connection, a certificate that does not check out, or a name that does not resolve | Sends it again later. |
| Any other 4xx | Gives up on this event. A 410 alone does not turn the endpoint off. |
| A redirect (3xx) | Gives up on this event. OPEN never follows a redirect, so register the final URL. |

OPEN waits 3 seconds to connect, 5 seconds for your server to say anything, and 15 seconds in all. Past that the try failed, and you may get the event again even if you handled it.

If your receiver cannot check a signature because it may have the wrong secret, for example during a rotation, answer with a 500, not a 401. Then OPEN sends the event again when you have fixed it.

### When OPEN sends an event again

OPEN tries an event up to 8 times by default. After each failed try it waits longer: about 1, 3, 9, 27, 81, and 243 minutes, and then 12 hours, each with up to a quarter more at random. So the last try comes 18 to 23 hours after the first, or later if your endpoint was resting (below). Every try has the same `webhook-id` and the same body, with one exception: if you can no longer read the match behind a `rating.updated`, `match` becomes null.

A `Retry-After` header with a 5xx, 408, 425, or 429 can make a wait longer, up to 12 hours. It can be a number of seconds or a date. It never makes a wait shorter.

After a failure of the kind that OPEN sends again, your endpoint rests: nothing at all is sent to it for 1 minute. This is also so after the last try of an event. Each failure in a row doubles that, up to 30 minutes. `Retry-After` can make a rest longer too, up to an hour. Events that wait for a rest to end do not use up a try. Any answer that ends an event, a 2xx or a refusal, starts the count again at 1 minute. A new URL ends a rest at once, and so does turning the endpoint off and on again. Turn it on again soon: an event that comes due while it is off is dropped.

An event that is 72 hours old is never sent. If your server was down for days, read the current ratings and matches through the API.

### When OPEN turns an endpoint off

OPEN turns off an endpoint that takes nothing for days. All of these must be so:

- Your server has answered no event with a 2xx for at least 72 hours since a try failed. Every other result counts as a failure here: no answer, a 5xx, a 401 or 404, a redirect.
- At least 5 events (the default, which OPEN can change) have been lost since then: OPEN tried them and gave up.
- OPEN gave up on them on at least 3 different days, in UTC.

One 2xx starts all of this again, and so does a new URL. So one outage of a few hours does not turn an endpoint off, however many events it costs, and neither does one event that your server refuses. An endpoint that never works, and gets an event every day, is turned off after 3 to about 5 days.

OPEN learns that your server works only from a 2xx. So failures far apart count together when no event was delivered between them. For example, an outage over midnight UTC costs you events on two days. If your server then fails again on a third day, and took no event in between, OPEN can turn the endpoint off. An outage of more than a day can cost you events on three days by itself.

OPEN then emails the owner of your application once, at the address they use to log in to OPEN. The endpoint shows `active` false and `disabled_by_open` true. If you turn an endpoint off yourself, `disabled_by_open` is false. Turning off an endpoint that OPEN already turned off changes nothing: `disabled_by_open` stays true.

While the endpoint is off, OPEN sends nothing to it. New changes write no event for it, and events that still wait are dropped when they come due. You cannot get them later. Your other endpoints go on as before.

To turn it on again:

1. Fix your server, so that it answers events with a 2xx.
2. Send a `PATCH` with `{"active": true}`. If the URL was wrong, send the new `url` in the same request. A new URL alone does not turn the endpoint on.
3. Read the ratings and matches you missed through the API.

OPEN sends new events at once, and counts the failures from zero.

### Keep up

OPEN starts no new request to your application once its requests that ended in the last minute took 30 seconds together. All your endpoints share those 30 seconds. The rest of your events wait, and use up no try. So receivers that take 4 seconds per event get about 8 events a minute together, and one that answers at once gets many more. Store the event, answer, and do the work after.

Most events are sent within seconds of the change. They can take minutes when OPEN is busy, such as while it recalculates every rating or sends many events to slow receivers.

Events from before OPEN started to send webhooks are not sent.

### How long OPEN keeps an event

OPEN deletes an event, and its record of each try, about 30 days after the change. Deleting an endpoint deletes both at once. You cannot list past events or ask for one again.

## Change, turn off, or delete an endpoint

Send a `PATCH` with only what changes: `url`, `events`, or `active`. `events` replaces the whole list. A null is refused.

Set `active` to false to turn the endpoint off, and to true to turn it on again. `disabled_at` says when it was turned off, and `disabled_by_open` whether [OPEN did it](#when-open-turns-an-endpoint-off) because it kept failing.

A new URL keeps the signing secret. If the old receiver should not have it, rotate the secret too.

A delete removes the endpoint with its URL, its secrets, its events, and the record of each try to send them. It cannot be undone.

## Rotate the secret

`rotate_webhook_secret` answers with the endpoint and a new `secret`, once. The old secret stays valid until `previous_secret_expires_at`, 24 hours later by default. During that time each request has two signatures, one made with each secret, so you can switch without dropping an event:

1. Rotate, and store the new secret.
2. Deploy the new secret to your receiver before the old one ends.

Only one old secret is kept. If you rotate again during that time, the secret you just replaced becomes the old one, and the one before it ends at once.

If you lose the answer to a rotation, your receiver still has the old secret, which works until `previous_secret_expires_at`. Do not rotate again right away: that ends the old secret at once, and your receiver cannot check events until it has the newest one. Choose one of these before the old secret ends:

- **No gap:** register a second endpoint with the same URL and events, and store its secret. Make your receiver accept either secret, then delete the first endpoint. While both exist, an event may reach you twice.
- **Short gap:** rotate again, and give your receiver the new secret at once.

If a secret leaked, rotate twice, then use the secret from the second answer. The leaked one ends at the second rotation.
