# 0135. Webhook events are written with the change, one row per endpoint

- Status: Accepted
- Amends: [ADR 0134](0134-webhook-endpoint-registration.md) (what each event holds and who gets it)
- Amends: [ADR 0048](0048-account-deletion.md) (deletion also deletes the Player's waiting rating events, under the Player lock)
- Amends: [ADR 0013](0013-match-confirmation-and-changes.md) (two more signals, `match_corrected` and `match_voided`, sent whether or not the match counted)
- Amends: [ADR 0090](0090-partner-match-correction-and-void.md) (the outbox exists, and has signals of its own)
- Amended by: [ADR 0136](0136-signed-webhook-delivery.md) (#86: OPEN sends the events, each has a state, and a lost queue message is found again)
- Amended by: [ADR 0138](0138-webhook-test-events-in-the-sandbox.md) (#88: a test event names no player and no match)
- Date: 2026-12-13
- Amended by: [ADR 0150](0150-no-external-ratings.md) (#746: `rating.updated` loses `imported_reliability`, so the payload version is 2)
- Amended by: [ADR 0170](0170-shown-ratings-never-below-2.md) (#863: each rating sent is the shown one, never below 2.0)
- Amended by: [ADR 0178](0178-load-parameter-set-v2.md) (#881: `old_rating` is null when the rating before is from another parameter set)

This answers issue #85. Signing, delivery, and retries (#86), automatic disabling and the admin (#87), and test events (#88) are separate. OPEN sends nothing until #86 lands.

## Context

A platform that shows an OPEN rating needs to hear when it changes. A message sent from inside a request can be lost, or can tell about a change that was then rolled back. An event also leaves OPEN, so it must never say more than the application could read for itself, and a player who removes an app must stop being in its events.

## Decision

### The outbox

- **One row per endpoint**, `webhooks.WebhookEvent`, written in the transaction that makes the change. A change that rolls back leaves no event, and an event that cannot be written rolls the change back.
- **One task per row**, `apps.webhooks.tasks.deliver_event`, queued after the commit on the `webhooks` queue with the row id only. A broker outage is logged by row id and error class. The change and the row stay. #86 queues such a row again.
- **The event ID is shared by the endpoints of one application**, so a receiver that runs two endpoints while it changes a secret can drop the copy. It differs between applications, so two of them cannot match up what they were sent.
- **The body is stored and never rebuilt**, so a retry sends the same body. The one exception is a match the application may no longer read (see "Who gets an event").
- The list of event types is `WebhookEventType`. The old name of that list, `WebhookEvent`, is now the outbox row.

### The body

- An envelope: `id`, `type`, `version` (1), `created_at`, and `data`. Times have the format of the rest of the API. Adding a field keeps the version. Removing or renaming one, or changing what one means, needs a new version.
- `rating.updated` uses the names of the partner rating reads, plus `old_rating`, `old_reliability`, and `match`. Its values are the stored ones, never computed. A rating never comes without its reliability, the old one included.
- Only singles and doubles are sent. A doubles category names the gender division (ADR 0086).
- An event is written only when a value it shows changed. A replay moves `calculated_as_of` on every rating, and without this rule each one would send an event for every linked player.
- When a replay removes a rating, the event holds nulls for the new values and the old pair. The API stops showing that rating, so a platform must not keep it.
- `match` in `rating.updated` is the match's code only when the receiving application may read that match. It is null for any other application, and for a replay. Partner rating history names no match either (ADR 0086).
- Match events hold the match's code, the application's own `external_id`, and the status. `match.updated` also names the correction and its status, only when the same application submitted the correction. There are no players, scores, or reason, and nothing says who acted. The application reads the match with its code.

### When a match event is sent

- `match.confirmed`: each time a match becomes confirmed. It can come again for one match, after a dispute is withdrawn or settled.
- `match.updated`: a match was corrected. There is one event, about the old match, and no extra `match.confirmed` for the new one. If the new match is pending, `match.confirmed` comes when it is confirmed.
- `match.deleted`: a match was voided and nothing replaces it, whoever voided it and whatever its status was. Expiry counts.
- An application's own changes send events too, since several systems may share one application.
- Out of its trial, an application ends a dispute on its own direct match (ADR 0128). Its void sends `match.deleted`. Its correction sends `match.updated` with a pending correction, and `match.confirmed` comes once the players confirm that one. A direct match recorded pending because it repeats a result that rests on its players sends `match.confirmed` only then too.
- A dispute, a hold, a vouch, and the end of a hold send no match event. `match.confirmed` is sent for a match on hold as for any other. The rating change that follows sends `rating.updated` with `match` null, since a replay makes it.

### Who gets an event

- Every event: the application is approved and holds `webhooks:manage`, and the endpoint is on and asked for the type.
- `rating.updated`: the application holds `ratings:read`, has a confirmed link to the player that counts, and the player's ratings are shared with partners (ADR 0123). A player aged 13 to 17 is shared like an adult. An Organizer's link counts while that Organizer still acts for the application: it owns it or granted it. Whether the Organizer is verified is not part of the rule, as in the partner rating reads (ADR 0086).
- Match events: the application holds `matches:read`, submitted the match, and may still read it. Issue #1's F9 also named applications linked to a participant. They get none, because the API does not show them the match.
- A player's report that an application's submission confirmed, for an Event or directly (ADR 0128), stays the player's match. The partner reads do not show it, so the application gets no match event about it, then or later, and a `rating.updated` after it has `match` null.
- No event tells an application about a dispute it has no part in. A rating that changes after one looks like any other replay's change. Out of its trial, an application's direct match is recorded pending only because of its own matches or ones it confirmed (ADR 0128), so a missing `match.confirmed` says nothing about a report it never touched.
- The same rules run again in the task. An event whose application may no longer have it is deleted. So removing an app, deactivating or deleting an Account, and removing a birth year and month stop waiting events too.
- A waiting rating event can also name a match its application may no longer read, because an Organizer removed its grant or the Scope Set became read only. While the application still has a link to the player that counts, such as the player's own, the event stays, since the rating is still the application's to know, and the check sets `match` to null in the stored body. When its only link was confirmed by the Organizer that removed its grant, that link stops counting too, and the event is deleted. The row links the match its body names, so the same rule decides at both times. If the application has two endpoints and one copy was already sent, the two copies can then differ in `match`.
- The check is one function, `outbox.recheck_event`. It says whether the event may go. #86 calls it before every try.
- A revoked or suspended application gets nothing, the voids of its own trial matches included.
- When an Organizer restores or corrects a voided match after a void dispute (ADR 0131), the application that submitted the voided match gets nothing. The new match belongs to the Organizer's member, and the API does not show it to the application.

### Retention

- A daily task deletes events older than `WEBHOOK_EVENT_RETENTION_DAYS`, fixed at 30, so an event lives about 30 days. Nothing is sent yet, so without it ratings would pile up with no limit.
- Deleting an endpoint deletes its events. Account deletion deletes the player's rating events, under the Player lock that a rating change takes first.

### Locks

- The chosen endpoints are locked `FOR KEY SHARE` in id order and read again before the rows are written. An endpoint being deleted at that moment then gets no event, instead of failing the change. Two changes never wait for each other.
- An update of an endpoint and a secret rotation lock it `FOR NO KEY UPDATE`, which does not conflict with that. So neither waits itself for a replay, one long transaction that holds the endpoint, and a replay does not wait for them. They can still wait behind a delete that waits for a replay, because that delete holds the application's row. An event can then be written while its endpoint is being turned off. The check before sending drops it.
- A delete locks the endpoint `FOR UPDATE`. It waits for a change that wrote an event to it, a whole replay included, and holds the application's row meanwhile.
- A path that deletes several events takes them in id order, or skips the locked ones.

## Consequences

- A change to a match or a rating now depends on the outbox. An error there rolls the change back, as ADR 0013 chose.
- Deleting an endpoint can make a match or a rating change wait for as long as the delete takes. A delete during a replay waits for the replay, and a suspension of that application waits for the delete.
- A replay that changes many ratings writes many rows and queues many tasks. Nothing groups them yet. While the broker is down, each of those tries to queue a task takes about half a second before it fails, when the broker refuses the connection.
- An application learns that a match it submitted was voided, but not why or by whom.
- An event can be about 30 days old when #86 first sends. #86 must decide what to do with events that waited.
- Whether an event reaches a partner within five minutes cannot be shown until #86 sends.

## Alternatives not chosen

- **Build the body when sending.** It would hold the newest rating, not the change, and two tries could differ.
- **One row per event, with a row per endpoint under it.** It saves little, and deleting an endpoint or a player would need two steps.
- **Queue a task without a row.** The broker could lose it, and it would have to carry the rating.
- **Send match events to every application linked to a player in the match.** It would tell an application about a match it cannot read.
- **Keep a dropped event with a status.** It would keep a player's rating for an application that may no longer have it.
