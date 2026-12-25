# 0075. In-app notifications and web push for match notices

- Status: Accepted
- Date: 2026-11-29
- Amended by: [ADR 0123](0123-players-aged-13-to-17-in-partner-sharing.md) (#535: players aged 13 to 17 are no longer left out of partner sharing), [ADR 0127](0127-notice-digest-and-daily-email-budget.md) (a match notification is made when its notice is stored for the digest)
- Amended by: issue #303, 2026-12-19 (a player may turn off the recorded match email, [ADR 0041](0041-recorded-match-notices.md); its in-app notification is then made with no email, so it is the one kind whose notification does not need an email or digest entry)

This answers task 1 of issue #369. It lays out the options and the decision for each question. The maintainer accepted every recommendation on #369. Tasks 2 (in-app notifications) and 3 (web push) of #369 build it.

## Context

OPEN tells players about a match by email only. `apps/matches/notices.py` and `apps/matches/emails.py` send the match confirmation request, the dispute and hold notices (#272), and the recorded match notice (ADR 0041), and `apps/exports/services.py` sends the "your export is ready" email (ADR 0051). Each goes through `queue_email()` and the outbox (ADR 0016). A player with the app open cannot see any of these in it. The app's only signal is the "Needs you" badge, which counts `GET /api/v1/me/matches/awaiting-confirmation`. It counts pending matches only: not disputes, holds, or recorded matches, and it cannot say what changed.

The app is a PWA at `app.openpb.org` (ADR 0061). Browsers can show web push notifications, and iOS can once the PWA is on the Home Screen. ADR 0061 keeps email as the main channel. #369 keeps that and adds two channels beside it: a list of notifications in the app, and web push to devices the player allows. The frontend side is openpickleball/frontend#340.

Rules that limit the design:

- Notices name no player, Event, Club, or Organizer, and quote no text another person wrote (ADR 0041, the Email rules). Organizer and Club security notices hold only OPEN Codes, a role, and a time (ADR 0057).
- The recorded match notice has no opt-out: it is a security notice (ADR 0041). So are the sign-in alert (ADR 0047) and the Organizer and Club security notices (ADR 0057).
- Account deletion removes all personal data ADR 0009's Retention section does not keep (ADR 0048). The data export returns the player's personal data (ADR 0051), and its coverage test fails on a new link to the Account until the issue decides.
- Every HTTP request to a URL someone outside OPEN chose goes through `apps/outbound_http` (ADR 0065). A push subscription's endpoint is such a URL: the player's browser picks it.
- Tasks run on four queues: `default`, `ratings`, `email`, and `webhooks` (ADR 0006).
- A signed-in session ends after `SESSION_IDLE_DAYS` (7) without use or `SESSION_MAX_AGE_DAYS` (30) after login, and an Organizer member's sooner (1 and 7 days).
- Players aged 13 to 17 are left out of all partner sharing (ADR 0009).
- #37 will batch confirmation requests into a digest with a daily email budget, because of the email provider's free daily cap (decision Q13 in #1).

## Decision

Each item gives the options, the decision, and why. The maintainer accepted every recommendation on #369. The decided questions at the end list the choices the maintainer made there.

### 1. Which notices make an in-app notification

Options: (a) every email OPEN sends; (b) the match notices and the export notice only; (c) only the confirmation request, which the "Needs you" badge already covers.

**Decision: (b).** One notification kind for each of these:

| Kind | Made when | Who gets it |
| --- | --- | --- |
| `match_confirmation_requested` | A confirmation request is sent, a trial match's included (ADR 0064) | Each Account the email goes to |
| `match_disputed` | `dispute_match` moves a Match into disputed (#272) | The other team's active Accounts, and the Event's Organizer members `settles_dispute` allows |
| `match_held` | `insert_draft` writes possible duplicate flags (#272) | The Accounts `vouch_level` allows, with the same per-recipient skip as the email |
| `match_recorded` | A match counts without the players' confirmation (ADR 0041), a moderator's release included | Each participant `participant_player` allows |
| `data_export_ready` | `build_data_export` finishes (ADR 0051) | The Account that asked |

Recipients always come from the code that picks the email's recipients, never from a rule of their own, so a notification goes to exactly the Accounts the email goes to.

These stay email only:

- **Sign-in alerts, MFA changes, Organizer and Club security notices, verification, and password reset.** A security notice must reach the person when someone else holds their session. A stolen session can open the app, mark a notification read, or turn push off on a device; it cannot unsend an email. An in-app copy adds little and could suggest the notice was seen when it was not.
- **Organizer and Club invites (ADR 0054, ADR 0055).** The invitee may have no Account, and the email holds a single-use key that must not be stored a second time.

The recorded match notice is a security notice too, but it also gets an in-app notification because the email still always goes. Hiding the in-app copy hides nothing. (Changed by issue #303: a player may turn that email off, and the in-app notification is then how they hear of the match. The maintainer accepted the weaker check, ADR 0041.)

### 2. What a notification stores

Options: (a) the rendered text, as the outbox stores the email; (b) a kind and a pointer, with the app building the wording; (c) nothing stored, the app derives a feed from the Ledger.

**Decision: (b).** A `notifications.Notification` row holds:

- `account`: the Account it is for.
- `kind`: one of the kinds above.
- `match`: the Match it points to, for the match kinds. Stored as a foreign key; the API returns the Match's OPEN Code, never a row id.
- `created_at` and `read_at` (null while unread).

No free text, no names, no scores, no Event, Club, or Organizer. The app builds the wording from the kind (for example "A match needs your confirmation") and reads the match through the match API, so the viewer's current permissions apply each time. A notification for a match the Account can no longer see (say, an Organizer member who was removed) shows the kind only, and the match link answers the match API's usual 404.

`data_export_ready` points at nothing. The export has no OPEN Code, and its download key is single use and is sent only by email (ADR 0051), so the notification must not hold it. The app shows "Your data export is ready. Use the link in the email we sent you." The notification is deleted with the export row (a foreign key to `exports.DataExport` with `CASCADE`), so it never outlives the link.

Why not (a): stored text goes stale when a match changes and would copy match details into a second table. Why not (c): a feed from the Ledger cannot hold a read state, and the hold and dispute recipient rules would have to be repeated in a query.

### 3. How long notifications are kept

Options: (a) 90 days after creation, read or not; (b) until 30 days after read, unread kept forever; (c) 90 days after creation or 30 days after read, whichever comes first; (d) the newest N per Account.

**Decision: (a), plus a cap of the newest 500 per Account.** It is easy to explain in the Privacy Policy, bounds storage, and needs one daily sweep task (`sweep_notifications`, on `default`, a beat entry like `sweep_data_exports`). An unread notification older than 90 days is about a match whose dispute or hold has ended on its own (`MATCH_DISPUTE_EXPIRY_DAYS`, `MATCH_DUPLICATE_HOLD_DAYS`), so there is little left to act on. The cap stops a large upload, or an Organizer member on many Events, from filling the table. (b) keeps unread rows forever, which ADR 0009 would need to justify. (c) adds a second clock for a small saving.

The match link keeps working after the notification goes: the Match is in the Ledger, and the player's match list (ADR 0072) still shows it.

### 4. Account deletion, the data export, and the inventory

- **Account deletion (ADR 0048).** `delete_account` gets a step that deletes the Account's notifications and push subscriptions. `CASCADE` on the Account is not enough, since a kept Account row is not deleted.
- **Data export (ADR 0051).** The export gets a `notifications` list (kind, match OPEN Code, created and read times) and a `push_subscriptions` list. For subscriptions, the export holds the push service's host and the created and last used times, not the full endpoint or its keys (decided question 6). The export coverage test then lists both models as exported. `format_version` stays `"1"` if the lists are only added; `docs/data-export.md` and the OpenAPI document change with them.
- **Personal data inventory.** Tasks 2 and 3 add `notifications.Notification` and `notifications.PushSubscription` and every field to `docs/privacy/personal-data-inventory.md` in the same pull request as the models. A notification is personal data: it ties an Account to a match event, and `read_at` records when the player opened the app. The endpoint is personal data: it is a long-lived identifier of one browser on one device at the push service. Neither is an identifying field under ADR 0009, but an Audit Event about either records no endpoint. The Privacy Policy notes must say that a device's push service (run by the browser's maker, not chosen by OPEN) receives an encrypted message, its size, and its time for each push.

### 5. One event, one notification, and #37's digest

Options: (a) one notification per email, so a batch email makes one notification listing many matches; (b) one notification per match event, whatever the email does.

**Decision: (b).** #369 asks for it, and it keeps the in-app list independent of #37: when the digest batches confirmation requests, or the daily budget defers one to the next day, the notification is still made at the event, in the same `on_commit` callback (or batch task) that decides the email's recipients. A rolled-back change makes neither. A Submission Batch of 50 matches makes up to 50 notifications for a player, one per match, while the email lists all 50 at once.

Push is where volume matters, so pushes are grouped (item 8): a batch sends one push per device, not 50. #37's email budget does not apply to in-app notifications or push, which cost nothing per message.

### 6. Turning channels off

Options: (a) a per-kind, per-channel preference model; (b) fixed channels, with push opt-in per device; (c) a single "notifications off" switch.

**Decision: (b), with no new preference model now.**

- Email stays as it is. Security notices, the recorded match notice among them, cannot be turned off (ADR 0041, ADR 0057). This work adds no email opt-out. A later issue could let a player who uses the app turn off non-security match emails, which would also ease the email cap (Q13), but it needs its own field and a privacy review.
- In-app notifications are always made. They are seen only inside the app, so a switch would protect nothing.
- Push is off until the player allows it on a device. The app asks only after the player taps "Allow notifications on this device" (frontend#340), the browser asks for permission, and only then does the app register a subscription. Removing the subscription, or the browser's permission, turns that device off. No setting is stored apart from the subscription row itself.

(a) can come later if players ask for it. Starting with it adds a model, an inventory entry, and settings UI before anyone needs them.

### 7. Web push subscriptions

- **Storage.** A `notifications.PushSubscription` row holds `account`, the endpoint URL and the `p256dh` and `auth` keys, `created_at`, and `last_used_at`. The endpoint and keys are encrypted with `EncryptedTextField` (ADR 0046): the `auth` secret is a secret, and the endpoint identifies a device. A keyed hash of the endpoint (`endpoint_hash`) is unique, so the same browser registering again updates its row, and a second Account signing in on the same browser takes the row over. At most 10 subscriptions per Account; registering an eleventh deletes the least recently used one.
- **Registration.** `POST /api/v1/me/push-subscriptions` and `DELETE` of one, behind sign-in and the per-Account throttle, like the rest of `/api/v1/me/`. The endpoint must pass `validate_destination()` (ADR 0065) and the push host allowlist below, or it gets a 400 with a fixed message that never echoes the URL.
- **Sign out of that device.** Options: (a) a foreign key to the session's `usersessions.UserSession` with `CASCADE`, so any end of the session deletes the subscription; (b) a nullable link to the session, deleted on an explicit sign-out (`user_logged_out`, which already deletes the `UserSession` row in `apps/accounts/receivers.py`) or when the player ends that session from the session list, and kept when the session only times out. **Decision: (b), with a 60-day limit:** a subscription the app has not registered again in 60 days is deleted by the sweep. Under (a), a player who does not open the app for 7 days (1 day for an Organizer member) would stop getting pushes, which defeats the point of push. A push names no one (item 9), so a device whose session timed out learns nothing from one, and tapping it asks for sign-in. The app registers again each time it opens signed in, which refreshes `last_used_at`. The app also calls `PushSubscription.unsubscribe()` in the browser on sign-out.
- **Account deletion** deletes them (item 4), and an inactive Account gets no push: the send task checks `is_active`.
- **The push service says it is gone.** A 404 or 410 deletes the subscription.

### 8. Sending

- **From a Celery task, never in the request.** The callback that makes the notifications queues `send_push(notification_ids)` with row ids only, after commit. The task loads the Account's subscriptions and sends one request per device.
- **Which queue.** Options: `webhooks`, `default`, or a new `push` queue. **Decision: `webhooks`**, through a route for `apps.notifications.tasks.send_push` (ADR 0006 routes by name, and a task outside a pattern would land on `default` silently). Push requests go to outside URLs that can be slow, which is what that queue isolates from email and ratings. A new queue would mean a deploy change to every worker's `-Q` list for little gain at this volume.
- **Grouping.** One push per device per callback or batch task, not per notification. A batch of 50 matches sends a player's phone one push ("You have new match notices"), and the `Topic` header lets the push service replace an earlier push that was not yet delivered. `TTL` is one day and `Urgency` is `normal`, so a phone that is off does not get a stale pile.
- **Retries.** Network errors, timeouts, 429, and 5xx retry up to three times with backoff and jitter, honoring `Retry-After`. 404 and 410 delete the subscription. Any other status drops that push and keeps the subscription. There is no outbox: a lost push is fine, because the in-app list holds the notification.
- **Logs.** Only the notification and subscription row ids, the reason code from `apps/outbound_http`, and the status code. Never the endpoint, its host, or the keys.

### 9. What a push carries

Options: (a) the kind and a link; (b) no payload, and the service worker fetches the notification list; (c) rendered text with match details.

**Decision: (a).** The payload is JSON with `kind` and `url` (`/matches/{OPEN Code}`, or `/notifications` for a grouped push or the export), encrypted for the device (RFC 8291). The service worker shows fixed wording for the kind. Nothing on a locked screen names a player, an Event, a Club, or an Organizer, or shows a score. An OPEN Code is not a name, and the wording does not show it. (b) is more private still, but the service worker would need a signed-in fetch while handling the push, which fails once the session has timed out (item 7) and is fragile on iOS. (c) breaks ADR 0041's rule.

If the frontend uses Declarative Web Push on iOS (where the payload itself describes the notification), the payload also carries that fixed, generic wording from OPEN. It still names no one.

### 10. VAPID keys

- **Settings.** `VAPID_PRIVATE_KEY` (a P-256 private key, a secret, from the environment) and `VAPID_SUBJECT` (a `mailto:` or `https:` contact, which Apple's push service requires). The public key is derived from the private key, never set on its own, so the two cannot disagree. The app reads the public key from a small API operation (for example `GET /api/v1/push/config`), so the frontend build needs no key.
- **Fail closed.** Production refuses to start without a valid key and subject, as for `FIELD_ENCRYPTION_KEYS` (`required=not DEBUG`). With DEBUG on and no key, push registration answers that push is off. The alternative, push quietly off in production when unset, was rejected (decided question 7).
- **Rotation.** A subscription is bound to the public key it was made with, so a new key invalidates every subscription: the push services answer 401, 403, 404, or 410, and the app must register again. Unlike `FIELD_ENCRYPTION_KEYS`, a list of keys cannot help. Rotate only after a leak, and treat that send's 403s as gone (delete the subscription) during the change.
- The key never appears in logs, errors, or Sentry events; task 3 checks that `config/sentry.py`'s scrubbing covers the new setting.

### 11. Outbound HTTP and SSRF

Push endpoints are URLs the player's browser chose, so a crafted client could register any URL. Every push request goes through `apps/outbound_http/client.py` (ADR 0065): `https` on port 443, global addresses only, the name resolved once and the checked address used, no redirects, no retries in the client, the 15-second deadline, a capped response. The push request sets `TTL`, `Urgency`, `Topic`, `Content-Encoding: aes128gcm`, `Content-Type`, and `Authorization: vapid t=..., k=...`, none of which the client refuses.

On top of that, **decision: a fixed allowlist of push service host suffixes** in `config/settings.py`, never read from the environment, like the client's other limits. It holds the hosts the major browsers use today (for example `fcm.googleapis.com`, `updates.push.services.mozilla.com`, `web.push.apple.com`, `*.notify.windows.com`). Without it, any account could make OPEN's worker send signed POSTs to any public https server, a small amplifier for abuse. The cost: a browser with a new push service fails to register until the list is updated.

### 12. The library

Options:

- **(a) pywebpush.** The common Python library. It sends with `requests`, which bypasses `apps/outbound_http` (ADR 0065 forbids that), so OPEN would use only its encryption and VAPID helpers. It brings `http-ece`, `py-vapid`, and, in recent releases, `aiohttp` and its dependencies into `uv.lock`, each one more package for `scripts/audit_dependencies.py` to audit and Dependabot to update.
- **(b) http-ece for encryption, OPEN's own VAPID header and sending.** `http-ece` implements the `aes128gcm` content coding with the Web Push key derivation, and depends only on `cryptography`, which is already locked. The VAPID header is an ES256 JWT, which `pyjwt` (already locked, with `cryptography`) signs. Sending is `apps/outbound_http`. One small new package.
- **(c) All OPEN's own code.** RFC 8291 encryption (ECDH P-256, HKDF-SHA256, AES-128-GCM) and RFC 8292 VAPID on `cryptography` and `pyjwt`, about 150 lines, tested against RFC 8291 Appendix A's test vector. No new package, but OPEN maintains crypto code.

**Decision: (b)**, if `http-ece` is still maintained when task 3 starts (check its last release and open issues then); otherwise (c). Either way the package comes from PyPI, is pinned in `uv.lock`, and is audited like every other (#104). (a) is the most code for the least use.

### 13. iOS

ADR 0061 already notes that iOS shows web push only once the PWA is on the Home Screen. Also: the permission prompt must follow a tap, and iOS may end a subscription whose pushes are not each shown as a notification, so every push shows one (`userVisibleOnly`). Nothing in the backend differs for iOS beyond the `VAPID_SUBJECT` rule and the Apple host on the allowlist. In-app notifications work in every browser, so iOS players without the Home Screen app still see them. The frontend can ship iOS push later (#369's frontend note).

### 14. Players aged 13 to 17

Options: (a) the same as adults; (b) in-app only, no push, until 18.

**Decision: (a).** Every notification is about the player's own match or export and goes to their own Account, exactly as the email does today. A push names no one and goes only to a device where the player allowed it. A push service is not a partner: it is the browser's own delivery channel, it gets only an encrypted message, and ADR 0009's exclusion from partner sharing does not reach it. The Privacy Policy notes cover it the same way for every age.

## Consequences

- **Privacy.** Two new tables of personal data. A notification adds one new fact OPEN did not hold before: when the player read it. The endpoint ties OPEN to a device identifier at an outside push service, so each push tells that service that a message for that device left OPEN, and when. Neither table holds names, scores, or another person's text, and both are deleted with the Account, exported, and swept.
- **Security.** Push adds an outbound path to outside URLs, held by the SSRF client and the host allowlist, and one new secret, the VAPID key. A stolen VAPID key lets someone push to OPEN's subscribers until the key is rotated, which ends every subscription. Security notices stay on email, out of a stolen session's reach.
- **Cost.** Browser push services are free and need no account or agreement. Storage is small: a notification row is about 100 bytes, so 10,000 players with 500 each at the cap is under 1 GB, and 90-day retention keeps most far below that. Worker load is one HTTPS request per device per grouped push on the `webhooks` queue. A 1000-match upload with 2,000 players sends about 2,000 to 4,000 requests, in minutes on one worker. No paid service or tier is involved. In-app notifications could later reduce email volume against the provider's free cap.
- **Work.** `apps/matches/notices.py`, the batch task, the trial and release notices, and `build_data_export` each call one `notify()` helper next to the email. Two new models, two new API groups, a sweep task, a beat entry, a route, settings, and a frontend service worker (frontend#340).
- Tapping a push for a timed-out session asks the player to sign in first.
- The "Needs you" badge stays: it counts matches awaiting the player, while the unread count counts notifications. The app may show both. A later change could mark a confirmation request read when the player confirms or disputes the match.

## Decided questions

The maintainer decided these on #369, taking the recommended option each time.

1. Retention: 90 days after creation with a 500 cap (decided), or until read plus 30 days.
2. Grouping: one push per device per callback or batch (decided), or one push per notification.
3. Queue: `webhooks` (decided), or a new `push` queue.
4. Sign-out: keep a subscription when its session only times out, with a 60-day limit (decided), or delete it with the session.
5. The push host allowlist on top of the SSRF client (decided), or the SSRF client alone.
6. Data export: the push service's host and times only (decided), or the full endpoint URL too.
7. VAPID keys: required in production (decided, as #369 asks), or push off when unset, so a deployment can run without it.
8. Library: `http-ece` with OPEN's own VAPID header (signed with `pyjwt`) and sending (decided), or no new package at all.
9. Players aged 13 to 17: the same as adults (decided, because a push names no one), or no push until 18.
10. Letting players turn off non-security match emails once in-app notifications exist: left to a later issue (decided). This work adds no email opt-out.

## Alternatives considered

- **Security notices in the app too.** Rejected: a stolen session could read and dismiss them, and email already reaches the player outside the session.
- **Rendered text in each notification.** Rejected: it copies match details into another table, goes stale, and risks a name slipping in.
- **A feed computed from the Ledger.** Rejected: no read state, and the dispute and hold recipient rules would be written twice.
- **Push without a payload.** Kept as the fallback if a payload ever needs more than a kind and a link; rejected for now because the service worker would need a live session to fetch anything.
- **A per-kind, per-channel preference model now.** Deferred: nobody has asked for it, and it adds data and UI before it is needed.
- **Sending push in the request.** Rejected: an outside service's latency would hold a web worker, and #369 forbids it.
- **pywebpush as is.** Rejected: it sends with `requests`, outside the SSRF client, and adds the most packages.
