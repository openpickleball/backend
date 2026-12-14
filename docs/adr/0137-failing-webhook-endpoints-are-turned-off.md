# 0137. OPEN turns off a webhook endpoint that keeps failing

- Status: Accepted
- Amends: [ADR 0134](0134-webhook-endpoint-registration.md) (OPEN can turn an endpoint off too, and the API says who did)
- Amends: [ADR 0136](0136-signed-webhook-delivery.md) (what happens to an endpoint that fails for days, and moderators see each try)
- Amends: [ADR 0029](0029-moderator-review-in-the-admin.md) (the `Moderator` group also holds `webhooks.view_webhookdelivery`)
- Date: 2026-12-13

This answers issue #87. Test events are #88's.

## Context

ADR 0136 lets an endpoint rest after a failure and gives up on an event after about a day. But it never gives up on the endpoint. A receiver that is gone for good keeps getting tries from the one worker that serves everyone. Its owner may not know that it is broken. And when a partner asks why events do not arrive, only someone with a shell can look.

Turning an endpoint off by mistake is worse than a few useless requests: the partner loses events until it notices.

## Decision

### When

OPEN turns an endpoint off right after a failed try, when all of this is so:

- The endpoint is on, the try used its current URL, and its application is approved.
- It has given no 2xx for 72 hours since a try failed (`failing_since`).
- At least 5 events that OPEN tried have ended without delivery since then (`WEBHOOK_DISABLE_AFTER_FAILED_EVENTS`, 1 to 100).

Every failed try sets `failing_since` when it is empty: no answer, a 5xx, a 404, a redirect, a URL the outbound client refuses. Only a 2xx, a new URL, or turning the endpoint on clears it. So a receiver that answers every event with a 401 for three days is turned off too. It takes no event, whatever it answers.

- **Why a time and a count.** The time alone would turn off an endpoint that gets one event a week and failed once. The count alone would turn off an endpoint after a bad deploy of five minutes that answers 404, since a 404 ends an event at once.
- **Why 72 hours.** An event is tried for at most 72 hours, so one from the start of the outage has had its whole chance. A weekend without staff is shorter. It is fixed in settings.
- **Why not `failures_in_a_row`.** It counts tries, not events, and a 4xx or a redirect resets it. It says how long to rest, and stays as ADR 0136 decided.
- **Only events OPEN tried count.** If OPEN was down, events expire without a try, and that is not the partner's failure.
- **No counter.** The lost events are counted from the outbox, only once the 72 hours have passed. A counter would have to change when events expire. That task locks the events first, so it could not lock the endpoint without a risk of deadlock.
- The decision follows a fresh failure, never a timer. An endpoint that was repaired during a quiet time is not turned off.

### What happens

- `disabled_at` is set, as when the partner turns the endpoint off, and `disabled_by_open` says that OPEN did it. The API shows both. No constraint ties the two columns together: while a deploy replaces the old release, the old code turns an endpoint on without knowing the new column, and a constraint would make that a 500.
- One Audit Event, `webhook.disable`, with no actor, the rule (`failing`), how many events were lost, and since when the endpoint failed. It has no actor application either. That foreign key would lock the application's row, and an Account deletion holds that row while it waits for the events.
- One email to the owner of the application, at the Account's login address, as for the approval email. It does not go to the security contact, which partners give for security problems. It names the client ID, the endpoint's OPEN Code, and the time, and says how to turn the endpoint on. It holds no URL, secret, event, or link.
- The email is stored in the same transaction as the turn off (ADR 0016). So a killed worker or a broker outage loses no email, and two tries that fail at once send one. If the email cannot be stored, that is logged and the endpoint stays off.
- Nothing is sent while the endpoint is off. Its waiting events are dropped when they come due, as before.
- The partner turns it on again with `active` true. That clears `failing_since` and the rest, so one more failure does not turn it off again: it takes another 72 hours. A new URL alone clears the time but does not turn the endpoint on.

### The delivery log

- `WebhookDelivery` has a read-only admin page. Nobody can add, change, or delete a try there, superusers included. The `Moderator` group can view it.
- It shows the event's ID, type, and status, the endpoint's OPEN Code and whether it is on, the application's client ID, the number of the try, the times, and the status code or kind of error. It never loads a URL, a secret, a body, a player, a match, or an application's name.
- A search by event ID or OPEN Code finds the tries of an event that was dropped too.
- Endpoints and events still have no admin page. Moderators have no switch to turn an endpoint off or on. They can suspend an application, which stops everything it does.
- The daily sweep already deletes the tries after 30 days (ADR 0136).

## Consequences

- An endpoint that loses fewer than 5 events in the 30 days OPEN keeps them is never turned off. It costs almost nothing.
- The 72 hours run from the first failure, also through a quiet time with no events. An endpoint that lost 5 events in a short outage, then got no event at all for three days, is turned off if its very next try fails, though it may have worked in between. OPEN cannot tell, since nothing was sent. The owner gets the email and can turn it on at once.
- If OPEN's own network failed for three days, every endpoint would look broken and would be turned off at its next failed try. The runbook says how to find and turn on the endpoints.
- An event whose tries all fail ends after about a day, so an endpoint that is simply down is turned off a little after three days.
- An owner who deleted their Account or is inactive gets no email. The API still shows `disabled_by_open`.
- An Account deletion that runs at the same moment can let one email go to the old address, as with the approval email.
- After a rollback to the release before this one, failures and successes do not change `failing_since`. The runbook says what to clear before rolling forward.

## Alternatives not chosen

- **Turn off at a 410.** Some senders do. But a wrong route or proxy can answer 410 for a moment, and an endpoint that is really gone is turned off after three days anyway.
- **Send the email from a task after the commit.** A worker killed in between would leave an endpoint off and nobody told.
- **Warn before turning off.** It would help, but it is a second email and a second state. The partner can turn the endpoint on at once, and reads what it missed through the API.
- **Keep the events of an endpoint that is off.** They hold ratings, and an endpoint can stay off for good.
