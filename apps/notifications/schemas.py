"""Request and response schemas of the notification and push operations
(issue #369, ADR 0075).

A notification is named by ``handle``, a keyed hash of its row id, and a
Match by its OPEN Code: never a row id.
"""

from datetime import datetime

from ninja import Field, Schema

from apps.notifications.models import NotificationKind

NOTIFICATION_PAGE_SIZE = 20
NOTIFICATION_MAX_PAGE_SIZE = 100
# Postgres takes a bigint OFFSET: a larger one would fail in the database.
NOTIFICATION_MAX_OFFSET = 2**63 - 1


class NotificationListIn(Schema):
    """Limit and offset paging, newest first."""

    limit: int = Field(NOTIFICATION_PAGE_SIZE, ge=1, le=NOTIFICATION_MAX_PAGE_SIZE)
    offset: int = Field(0, ge=0, le=NOTIFICATION_MAX_OFFSET)


class NotificationOut(Schema):
    """One notification. The app builds the wording from ``kind``."""

    handle: str = Field(
        description="The notification's handle, for marking it read.",
    )
    kind: NotificationKind
    match: str | None = Field(
        description=(
            "The OPEN Code of the Match it is about, or null for "
            "`data_export_ready`. Read the Match through the match API."
        ),
    )
    created_at: datetime
    read_at: datetime | None = Field(description="Null while unread.")


class NotificationListOut(Schema):
    """A page of the Account's notifications, newest first."""

    items: list[NotificationOut]
    count: int = Field(description="How many notifications the Account has.")
    unread_count: int = Field(description="How many of them are unread.")


class MarkedReadOut(Schema):
    """How many notifications were marked read."""

    marked: int


class PushConfigOut(Schema):
    """Whether push is on, and the key the browser subscribes with."""

    enabled: bool
    public_key: str | None = Field(
        description=(
            "The VAPID public key, an uncompressed P-256 point in urlsafe "
            "base64 without padding: the `applicationServerKey` for "
            "`PushManager.subscribe()`. Null while push is off."
        ),
    )


class PushKeysIn(Schema):
    """The browser's keys for the subscription (RFC 8291)."""

    p256dh: str
    auth: str


class PushSubscriptionIn(Schema):
    """The browser's ``PushSubscription.toJSON()``."""

    endpoint: str
    expirationTime: int | float | None = Field(
        None, description="Sent by the browser and ignored."
    )
    keys: PushKeysIn


class PushSubscriptionRemoveIn(Schema):
    """The endpoint of the subscription to remove."""

    endpoint: str
