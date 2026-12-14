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
- Those events ended on at least 3 different days, in UTC (`WEBHOOK_DISABLE_AFTER_DAYS_WITH_LOST_EVENTS`).

Every failed try sets `failing_since` when it is empty: no answer, a 5xx, a 404, a redirect, a URL the outbound client refuses. Only a 2xx, a new URL, or turning the endpoint on clears it. So a receiver that answers every event with a 401 for three days is turned off too. It takes no event, whatever it answers.

- **Why a time and a count.** The time alone would turn off an endpoint that gets one event a week and failed once. The count alone would turn off an endpoint after a bad deploy of five minutes that answers 404, since a 404 ends an event at once.
- **Why three days with a lost event.** OPEN learns that an endpoint works only when it sends something, so the 72 hours run on while no event comes. Without this, one bad deploy that cost 5 events, then three quiet days, then one more failure would turn off an endpoint that worked in between. An outage and one later failure fall on two days, or on three if the outage ran over midnight. An endpoint that is gone loses events day after day. The number is fixed in settings. The day is always UTC, never the current time zone, so the answer is the same wherever the code runs.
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
- The partner turns it on again with `active` true. That clears `failing_since` and the rest, so one more failure does not turn it off again: it takes another 72 hours. A try that began before that and fails after it turns nothing off, but it starts the new 72 hours and can let the endpoint rest for a minute, or up to an hour if the answer asked for it with `Retry-After`. A new URL alone clears the time but does not turn the endpoint on.

### The delivery log

- `WebhookDelivery` has a read-only admin page. Nobody can add, change, or delete a try there, superusers included. The `Moderator` group can view it.
- It shows the event's ID, type, and status, the endpoint's OPEN Code and whether it is on, the application's client ID, the number of the try, the times, and the status code or kind of error. It never loads a URL, a secret, a body, a player, a match, or an application's name.
- A search by event ID or OPEN Code finds the tries of an event that was dropped too.
- Endpoints and events still have no admin page. Moderators have no switch to turn an endpoint off or on. They can suspend an application, which stops everything it does.
- The daily sweep already deletes the tries after 30 days (ADR 0136).

## Consequences

- An endpoint that never works is turned off 3 to about 5 days after its first failure, if it gets an event every day or more often. One that gets one event a day takes 4 to 5 days. A busy one that gives only 5xx rests most of the time, so most of its events end only when they are 72 hours old, and it takes up to about 5 days too. One that gets one event a week takes about four weeks.
- An endpoint that loses fewer than 5 events in the 30 days OPEN keeps them is never turned off. It costs almost nothing.
- One mistake is still possible. An outage that runs over midnight loses events on two days. If other, separate failures lose events on a third day, 72 hours or more after the first failure, and there are 5 lost events in all, the endpoint is turned off, though it may have worked in between. An outage of more than a day can lose events on three days by itself, and then one such later failure is enough. OPEN cannot tell, since no event got a 2xx in between. The owner gets the email and can turn it on at once.
- If OPEN's own network failed for three days or more, every endpoint would look broken, and those that lost enough events would be turned off. Each owner gets an email and turns the endpoint on.
- An owner who deleted their Account or is inactive gets no email. The API still shows `disabled_by_open`.
- An Account deletion that runs at the same moment can let one email go to the old address, as with the approval email.
- After a rollback to the release before this one, failures and successes do not change `failing_since`. So a success meanwhile is not seen, and events lost before it still count after rolling forward. Turning an endpoint on does not clear `failing_since` or `disabled_by_open` either, so after rolling forward its next failed try can turn it off again at once, and one that the partner then turned off itself shows as turned off by OPEN (`docs/runbook.md`).

## Alternatives not chosen

- **Turn off at a 410.** Some senders do. But a wrong route or proxy can answer 410 for a moment, and an endpoint that is really gone is turned off after three days anyway.
- **Send the email from a task after the commit.** A worker killed in between would leave an endpoint off and nobody told.
- **Warn before turning off.** It would help, but it is a second email and a second state. The partner can turn the endpoint on at once, and reads what it missed through the API.
- **Keep the events of an endpoint that is off.** They hold ratings, and an endpoint can stay off for good.
