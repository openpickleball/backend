# The partner sandbox

The partner sandbox is the OPEN backend running on your own machine, with made-up data (#74, ADR 0114). Use it to build and test an integration: get a token, submit matches, read ratings, and see the errors and limits production gives. Nothing you do in the sandbox reaches production, and sandbox credentials never work there.

This page is the source for the partner docs page (#184).

## What you need

- Docker with Docker Compose v2.
- The file `sandbox/compose.yaml` from the OPEN backend repository. You do not need a clone of the repository or any Python tools: save that one file as `compose.yaml` in an empty folder.
- For Log in with OPEN only: Node and pnpm, to run the OPEN app (see "Log in with OPEN"). The `.nvmrc` at the root of the frontend repository names the Node version.
- The name of a published backend image, `ghcr.io/openpickleball/backend:<commit>`. Images are tagged only with a full 40-character commit SHA, never a version. Use the commit of the latest release: on the backend repository's Releases page (`https://github.com/openpickleball/backend/releases`), the latest `v*` release names the commit its tag points to. Without a browser, `git ls-remote --tags https://github.com/openpickleball/backend` lists each tag; use the SHA on the `v*` line ending in `^{}`, which is the commit itself. Use the full SHA, not the short one.

## Start the sandbox

From the folder that holds `compose.yaml`:

```bash
OPEN_SANDBOX_IMAGE=ghcr.io/openpickleball/backend:<commit> docker compose up -d --wait
```

The first start pulls the images, creates the database, and seeds the made-up data. It then serves the API at `http://localhost:8000`. Nothing listens on any other address: the database and Valkey are reachable only inside Docker.

Keep `OPEN_SANDBOX_IMAGE` set (or export it) for every `docker compose` command below.

## Get the credentials

The setup step prints the credentials and the OPEN Codes:

```bash
docker compose logs setup
```

It prints:

- the base URL, `http://localhost:8000`, and the token URL, `http://localhost:8000/oauth/token/`;
- `client_id` `open-sandbox-client` and its client secret. Both are published sandbox values, the same for everyone, and they are not secrets;
- the scopes the application holds: every scope in the `submitter` Scope Set;
- for Log in with OPEN: the authorize URL `http://localhost:5173/oauth/authorize/`, the redirect URI `https://localhost:8443/callback`, the scopes a player's token may hold (`eligibility:read profile:read ratings:read`), and the player password. The password is a published sandbox value too, the same for every seeded player;
- the Organizer's, the Event's, and the Club's OPEN Codes;
- how to get the rating card of `sandbox-player-1`, the one seeded player who starts linked to your application for it: the operation, their OPEN Code, and the site where the card shows, `http://localhost:8081`. See "Show a rating card" below;
- each made-up player's platform player ID (`sandbox-player-1` to `sandbox-player-10`), OPEN Code, sign-in email (`sandbox-player-1@sandbox.invalid` and so on), and name.

The credentials, the player password, the sign-in emails, and the platform player IDs are fixed. OPEN Codes are random, so they change after a reset: always use the codes setup printed.

`sandbox-player-9` is a made-up player aged 15. Partners see a player aged 13 to 17 like an adult: the OPEN Code, the ratings, and your own platform player ID. To see `found: false` in a ratings lookup, send a platform player ID that no player is linked to, such as `sandbox-player-unlinked`.

A ratings lookup by platform player ID also needs the Organizer's OPEN Code, for example `/api/v1/partner/ratings?organizer=<Organizer code>&platform_player_id=sandbox-player-1`. Without `organizer` it answers 422. Add `include_peaks=true` for each player's peak ratings ([what they mean](../peak-ratings.md)). The sandbox players have too few matches for one, so `peaks` is empty for all of them. That is the answer to test for "not enough reliable matches yet".

The data also holds Event matches your application already submitted (external IDs starting `sandbox-seed-`), one of them disputed and one voided. That prefix is reserved for the seed: do not give your own matches external IDs that start with `sandbox-seed-`, or the check below will not count them.

## Show a rating card

A rating card shows only for a player who linked your application, and only on the sites your application registered. In the sandbox, `sandbox-player-1` starts linked with `ratings:read`, and the one registered site is `http://localhost:8081`.

Get an access token ("Get a token and make a request" below), then ask for the card with the OPEN Code of `sandbox-player-1` that setup printed:

```bash
curl -s -X POST -H "Authorization: Bearer <access token>" -H "Content-Type: application/json" -d '{"players": ["P-XXXX-XXXX"]}' http://localhost:8000/api/v1/rating-cards
```

Save this as `index.html` in an empty folder, with the `card` value from the answer:

```html
<!doctype html>
<script src="http://localhost:8000/embed/v2/card.js" async></script>
<open-rating-card card="..."></open-rating-card>
```

Serve the folder with `python3 -m http.server 8081` and open `http://localhost:8081`. The value works for one hour. On your real site, your server asks for a new one each time it builds the page (`docs/partners/rating-card.md`).

With the code of any other seeded player, the card says "Rating not available" until you link that player ("Log in with OPEN" below). On another address, `http://127.0.0.1:8081` included, the browser refuses to show the card. The card's profile link opens the OPEN app, so it works only while you run the app locally.

With the current `compose.yaml`, an image of release v0.3.0 or older says "Rating not available" for every player. Use the `compose.yaml` of that release's tag, or a newer image.

## Get a token and make a request

```bash
curl -s -u open-sandbox-client:<client secret> -d grant_type=client_credentials -d "scope=matches:read matches:write ratings:read" http://localhost:8000/oauth/token/
```

```bash
curl -s -H "Authorization: Bearer <access token>" http://localhost:8000/api/v1/partner/matches
```

The interactive API docs are at `http://localhost:8000/api/v1/docs`. In the sandbox, Try it out sends every method, writes included; on `https://api.openpb.org` it sends only GET requests. The match format is in the match payload documentation (`docs/partners/match-payload.md`).

## Send a match with no Event

The sandbox application is also approved to submit matches directly, so you can try a match with no Event. "Matches with no Event" in the match payload documentation (`docs/partners/match-payload.md`) explains these matches. Use two OPEN Codes that setup printed, and a date in the last 30 days, since an older one is refused with 422 `too_old`:

```bash
curl -s -X POST -H "Authorization: Bearer <access token>" -H "Content-Type: application/json" -d '{"external_id": "my-first-direct-match", "match_type": "league", "played_on": "<a recent date, YYYY-MM-DD>", "format": "singles", "team_a": [{"code": "<first OPEN Code>"}], "team_b": [{"code": "<second OPEN Code>"}], "games": [{"team_a": 11, "team_b": 7}]}' http://localhost:8000/api/v1/partner/matches
```

It answers 201 with `status` `pending`, because the sandbox application is in its trial period and stays in it ("The trial period" in the same document). In production, the trial period ends, and a match then answers `confirmed`, unless its players still have to confirm it. Some things to know:

- Name the players by OPEN Code. The seeded platform player IDs (`sandbox-player-1` and the rest) come from the Organizer's links, which count only for its Events. On a match with no Event they fail with `unmapped_player`.
- The seeded Club grants the sandbox application, so you may add `"club": "<Club code>"` with the code setup printed. `GET /api/v1/partner/clubs` lists it. Any other Club code gets 403 `forbidden`, the answer you get in production from a Club that has not granted your application, or that is not available now because an OPEN moderator took its page down. See "Naming a Club" in the same document.
- You cannot correct, void, or vouch for a match with no Event here. Each gets 409 `conflict`, as in any trial period.
- Sending the same request twice gives 409 `duplicate_match`, with `duplicate_external_id` on `external_id`, while the date played is within the last 30 days. Use a new `external_id` for each match, and the same one for a retry: a new one makes it a second match, which is `pending` here while the sandbox application is in its trial and counts too once it is confirmed.
- If you forget `event` on an Event match, the answer depends on the match. With any `club` but the seeded one it is 403 `forbidden`. With players named by the seeded platform player IDs it is 422 `unmapped_player`. With players named by OPEN Code it is 422 `match_type_required`, or a match recorded with no Event if you sent a `match_type`. In production, an application that is not approved to submit directly gets 403 `forbidden` every time.
- A sandbox set up with an older image may not have this approval or the Club's grant. Without the approval, every match with no Event gets 403 `forbidden`. Without the grant, only a match with no Event that names the Club does. Start it with a newer image and reset it (see "Reset").

## Log in with OPEN

The sandbox application is also approved for Log in with OPEN (account linking), so you can link a seeded player to your app and use the operations that need a player's token: `GET /api/v1/me`, `GET /api/v1/me/eligibility` (the player's age and gender division), and `PUT /api/v1/me/platform-link`. The sign-in and consent pages are the OPEN app's, so you run the OPEN app on your machine too.

**Run the OPEN app.** You need Node and pnpm. Clone `https://github.com/openpickleball/frontend`, then in its `app` folder:

```bash
pnpm install && pnpm dev
```

It serves the app at `http://localhost:5173` and passes `/api`, `/_allauth`, and `/oauth/` to the sandbox on `http://localhost:8000`. Open the authorize URL on `localhost:5173`, not on `localhost:8000`: the sign-in session lives on the app's address, as it does on `app.openpb.org` in production.

**Make PKCE and a state.** OPEN takes only S256 PKCE:

```bash
VERIFIER=$(openssl rand -base64 48 | tr '+/' '-_' | tr -d '=\n'); CHALLENGE=$(printf %s "$VERIFIER" | openssl dgst -sha256 -binary | openssl base64 -A | tr '+/' '-_' | tr -d '='); STATE=$(openssl rand -hex 16); echo "$VERIFIER $CHALLENGE $STATE"
```

**Open the authorize URL** in a browser, with your challenge and state:

```text
http://localhost:5173/oauth/authorize/?response_type=code&client_id=open-sandbox-client&redirect_uri=https%3A%2F%2Flocalhost%3A8443%2Fcallback&scope=profile%3Aread%20ratings%3Aread%20eligibility%3Aread&state=<state>&code_challenge=<challenge>&code_challenge_method=S256
```

**Sign in** as a seeded player, with a sign-in email setup printed (such as `sandbox-player-1@sandbox.invalid`) and the player password. No seeded player has two-factor authentication. A wrong password is refused, as in production. The app may then offer to add a passkey: choose "Not now".

**Allow** on the consent page. The browser then goes to `https://localhost:8443/callback?code=...&state=...&iss=http%3A%2F%2Flocalhost%3A5173`. If your app listens there (with a local certificate), it gets the code. If nothing listens, the browser shows an error page, but its address bar still holds `code` and `state`: copy the code from there (in some browsers the error page shows the authorize URL instead; then read the callback address from the browser's developer tools, Network tab). Check that `state` is the one you sent, and that `iss` is the address you opened the authorize URL on. **Don't allow** sends the browser to the same address with `error=access_denied`.

**Exchange the code** within 60 seconds, with the client secret and your verifier:

```bash
curl -s -u open-sandbox-client:<client secret> -d grant_type=authorization_code -d code=<code> -d redirect_uri=https://localhost:8443/callback -d code_verifier="$VERIFIER" http://localhost:8000/oauth/token/
```

It answers with the player's access token and a refresh token. **Use the player's token:**

```bash
curl -s -H "Authorization: Bearer <player access token>" http://localhost:8000/api/v1/me
```

```bash
curl -s -H "Authorization: Bearer <player access token>" http://localhost:8000/api/v1/me/eligibility
```

```bash
curl -s -X PUT -H "Authorization: Bearer <player access token>" -H "Content-Type: application/json" -d '{"platform_player_id": "my-player-1"}' http://localhost:8000/api/v1/me/platform-link
```

`GET /api/v1/me` answers the player's OPEN Code, the one setup printed, and a profile URL that opens the local OPEN app (`http://localhost:5173/players/<OPEN Code>`). `sandbox-player-9`, aged 15, links like an adult. After a player allows once, the next authorize request for the same scopes skips the consent page and goes straight to your redirect URI. The player can sign in to the OPEN app at `http://localhost:5173` to see and remove your app among their linked apps.

A seeded player can delete their Account in the OPEN app, as in production. That deletes their platform player link too, and setup then prints `(Account deleted: reset to restore)` on their line. Reset the sandbox to bring them back.

A sandbox set up with an older image has no redirect URI, no Log in with OPEN approval, and no player password, and setup says so in place of the Log in with OPEN lines. One set up before rating cards needed a linked app has no site registered for them, and setup says so too. Start it with a newer image and reset it (see "Reset").

## Receive webhooks

The sandbox sends webhook events, and it can send them to a receiver on your own machine. It can also send a made-up test event of any type when you ask. "Test your receiver in the sandbox" in the webhook documentation (`docs/partners/webhooks.md`) has the requests and a small receiver to copy. A token for them needs the `webhooks:manage` scope.

**The URL.** Register `http://host.docker.internal:<port>/<path>`. That name is your machine, as seen from Docker. Write it exactly so, in lower case, with `http` and a port from 1024 to 65535. The sandbox takes no other address on your machine or your network: not `localhost`, an IP address, or `https` with this name.

**Where your receiver listens.**

- **Docker Desktop** (macOS, Windows): `127.0.0.1` works.
- **Docker Engine on Linux:** `127.0.0.1` does not work, since the requests come in from Docker's network. Listen on the address this prints, usually `172.17.0.1`:

  ```bash
  docker compose exec worker getent ahostsv4 host.docker.internal
  ```

  `0.0.0.0` works too, but then everyone on your network can reach the receiver. A firewall on your machine can block the requests. Allow the port from Docker's networks if every try ends in a timeout.

**If that does not work,** for example with a Docker that gives your machine another kind of address, use a tunnel that gives your receiver a public `https` URL. The normal rules for a URL then apply.

**See each try.** `docker compose logs worker` has a line for each, such as `Webhook event 12 try 1: delivered (204).` or `try 1: retry (timeout).`

**If nothing arrives after several failures,** the endpoint is resting, for up to 30 minutes, and a new test event waits for that too. Turn the endpoint off and on again, or give it a new URL. An event that already failed still waits until its own next try is due.

**If your sandbox is older,** update both parts:

- The image. An older one answers 404 for the test operation and 422 for the URL of your own machine.
- `compose.yaml`. The `beat` service sends a failed event again. An older file has no `beat`, so it sends each event only once. With Docker Engine on Linux it also does not know the name `host.docker.internal`.

## Same behavior as production

The sandbox runs the production code with the production defaults: the same throttles, token lifetime, error codes, and idempotency rules. Production's scheduled tasks run too, as long as the sandbox is on, and they can change matches, your own included. A match held as a possible duplicate of an earlier confirmed match is voided after 14 days, and a disputed match, such as the seeded one, after 30 days. A match that only waits for its players, such as each match your application sends here during its trial, is voided by the first daily run (03:00 UTC) after 30 days from when OPEN recorded it, and you get `match.deleted`. About once a week they also recalculate the ratings, which can send you `rating.updated` events. Four things differ:

- the data;
- the approval: the sandbox application is approved with the `submitter` Scope Set, to submit matches directly, and for Log in with OPEN, with no review;
- the API reference pages, whose Try it out sends every method in the sandbox and only GET requests on production;
- webhooks: only the sandbox sends test events, and only the sandbox takes `http://host.docker.internal:<port>` as a webhook URL.

Emails print to the worker's log (`docker compose logs worker`).

## Lower the limits

To see a 429 or an expired token sooner, set one of these variables in your shell when you start the sandbox. Each defaults to production's value.

| Variable | Default | What it limits |
| --- | --- | --- |
| `API_PARTNER_THROTTLE_PER_MINUTE` | 120 | Partner API requests per application per minute |
| `API_PARTNER_THROTTLE_PER_DAY` | 10000 | Partner API requests per application per day |
| `OAUTH_TOKEN_THROTTLE_PER_MINUTE` | 30 | Token requests per client IP per minute |
| `OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS` | 3600 | Access token lifetime, 60 to 3600 seconds |

For example, to get a 429 after two requests a minute:

```bash
API_PARTNER_THROTTLE_PER_MINUTE=2 docker compose up -d --wait
```

Run the same command without the variable to go back to the default.

## Check your integration

After you have run your integration against the sandbox, run the check:

```bash
docker compose exec web python manage.py sandbox_check --client-id open-sandbox-client
```

It reports, one line each, `[pass]` or `[not yet]`:

- your application submitted matches of its own (not the seeded ones);
- it got a 409 `duplicate_match`. The single-match submit (`POST /api/v1/partner/matches`) and a correction (`PATCH /api/v1/partner/matches/{code}`) answer 409. The bulk endpoint reports a duplicate inside its 200 answer, in `failed`, and that is not counted. Submit one match twice to see it;
- it got a 429, and after the latest 429 it waited for `Retry-After` before its next request (an early request fails only the wait it came during; a new 429 that comes after a completed wait starts a fresh count);
- it got a new token after an earlier one expired. Use each token on the partner API: the sandbox deletes expired tokens each day, and then remembers only the ones you used.

The report is advisory. The sandbox runs on your machine, so it proves nothing to production. You may attach it to your production access request, and moderators read it as a help, not as a condition.

## Reset

To wipe the sandbox and start again from the same made-up data:

```bash
docker compose down -v && docker compose up -d --wait
```

## Stop

```bash
docker compose down
```

`down` keeps the data for the next start. `down -v` deletes it.
