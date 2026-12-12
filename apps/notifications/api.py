"""In-app notifications and web push subscriptions (issue #369, ADR 0075).

``me_router`` is mounted at /api/v1/me/: the signed-in Account's own
notifications (``list_my_notifications``, ``mark_notification_read``,
``mark_all_notifications_read``) and push subscriptions
(``register_push_subscription``, ``remove_push_subscription``).
``push_router`` is mounted at /api/v1/push/: ``get_push_config`` gives
the VAPID public key and documents the push payload. Every operation
needs sign-in and uses the Account throttle.

A notification is named by its handle (``public_notification_id``), a
keyed hash of its row id; another Account's handle gets the same 404 as
an unknown one. A refused push subscription is a 400 with fixed text
that never echoes the endpoint or a key.
"""

from django.http import Http404, HttpRequest
from ninja import Query, Router, Status
from ninja.errors import HttpError

from apps.matches.api import request_account
from apps.notifications import services, subscriptions
from apps.notifications.models import NotificationKind
from apps.notifications.schemas import (
    MarkedReadOut,
    NotificationListIn,
    NotificationListOut,
    NotificationOut,
    PushConfigOut,
    PushSubscriptionIn,
    PushSubscriptionRemoveIn,
)
from apps.notifications.vapid import public_key, push_enabled
from config.api_errors import ErrorResponse
from config.auth import account_auth, auth_session
from config.conflicts import Conflict, ConflictCode, conflict_responses
from config.throttling import account_throttle

me_router = Router(tags=["notifications"], auth=account_auth, throttle=account_throttle)
push_router = Router(
    tags=["notifications"], auth=account_auth, throttle=account_throttle
)

PUSH_OFF = "Push notifications are off."


@me_router.get(
    "/notifications",
    response=NotificationListOut,
    operation_id="list_my_notifications",
)
def list_my_notifications(
    request: HttpRequest, page: Query[NotificationListIn]
) -> NotificationListOut:
    """List your notifications, newest first, with how many are unread.

    Each names its kind and, for a match kind, the Match's OPEN Code; the
    app builds the wording from the kind and reads the Match through the
    match API. Notifications are kept 90 days, at most the newest 500.
    """
    account = request_account(request)
    rows, count, unread = services.list_notifications(
        account, limit=page.limit, offset=page.offset
    )
    return NotificationListOut(
        items=[
            NotificationOut(
                handle=services.public_notification_id(row),
                kind=NotificationKind(row.kind),
                match=str(row.match.public_code) if row.match else None,
                created_at=row.created_at,
                read_at=row.read_at,
            )
            for row in rows
        ],
        count=count,
        unread_count=unread,
    )


@me_router.post(
    "/notifications/read-all",
    response=MarkedReadOut,
    operation_id="mark_all_notifications_read",
)
def mark_all_notifications_read(request: HttpRequest) -> MarkedReadOut:
    """Mark every unread notification of yours read. Returns how many."""
    return MarkedReadOut(marked=services.mark_all_read(request_account(request)))


@me_router.post(
    "/notifications/{handle}/read",
    response={204: None, 404: ErrorResponse},
    operation_id="mark_notification_read",
)
def mark_notification_read(request: HttpRequest, handle: str) -> Status[None]:
    """Mark one of your notifications read, by its handle.

    Marking it again changes nothing. An unknown handle, and another
    Account's, get the same 404.
    """
    if not services.mark_read(request_account(request), handle):
        raise Http404
    return Status(204, None)


@me_router.post(
    "/push-subscriptions",
    response={204: None, 400: ErrorResponse, 409: ErrorResponse},
    operation_id="register_push_subscription",
    openapi_extra=conflict_responses(ConflictCode.PUSH_OFF),
)
def register_push_subscription(
    request: HttpRequest, payload: PushSubscriptionIn
) -> Status[None]:
    """Turn on push notifications on this device.

    Send the browser's `PushSubscription.toJSON()` after the player
    allowed notifications, and again each time the app opens signed in,
    which keeps the subscription from expiring (it is deleted after 60
    days without one). The same browser registering again updates its
    subscription; signing out of this device, or ending this session from
    the session list, deletes it. An Account keeps at most 10; one more
    deletes the least recently registered. The endpoint must be an https
    URL of a known push service: anything else gets 400 with fixed text.
    409 while push is off (`get_push_config` says so).
    """
    if not push_enabled():
        raise Conflict(ConflictCode.PUSH_OFF, PUSH_OFF)
    try:
        subscriptions.register(
            request_account(request),
            endpoint=payload.endpoint,
            p256dh=payload.keys.p256dh,
            auth=payload.keys.auth,
            session_key=auth_session(request).session_key,
        )
    except subscriptions.InvalidSubscription as error:
        raise HttpError(400, str(error)) from None
    return Status(204, None)


@me_router.delete(
    "/push-subscriptions",
    response={204: None},
    operation_id="remove_push_subscription",
)
def remove_push_subscription(
    request: HttpRequest, payload: PushSubscriptionRemoveIn
) -> Status[None]:
    """Turn off push notifications on this device.

    Send the endpoint the browser subscribed with. Answers 204 whether or
    not this Account had a subscription for it.
    """
    subscriptions.remove(request_account(request), payload.endpoint)
    return Status(204, None)


@push_router.get(
    "/config",
    response=PushConfigOut,
    operation_id="get_push_config",
)
def get_push_config(request: HttpRequest) -> PushConfigOut:
    """Whether push notifications are on, and the key to subscribe with.

    Pass `public_key` as the `applicationServerKey` to
    `PushManager.subscribe()` with `userVisibleOnly: true`, then send the
    subscription to `register_push_subscription`.

    Each push is a JSON object encrypted for the device (RFC 8291,
    `aes128gcm`) with two fields and nothing else, so a locked screen
    never shows a name, a score, or another person's text:

    - `kind`: `match_confirmation_requested`, `match_disputed`,
      `match_held`, `match_recorded`, `match_voided`,
      `match_void_disputed`, or `data_export_ready` when the
      push is about one notification, or `notifications` when it groups
      several (one push per device per event, however many matches).
    - `url`: the app path to open: `/matches/{OPEN Code}` for a match
      kind, or `/notifications` for `data_export_ready` and for a
      grouped push.

    Show fixed wording for the kind. A push expires after a day, and a
    later push with the same `Topic` replaces one not yet delivered.
    """
    key = public_key()
    return PushConfigOut(enabled=key is not None, public_key=key)
