"""Web push subscriptions (issue #369, ADR 0075 item 7).

A browser's endpoint is a URL someone outside OPEN chose, so registration
checks it with the outbound client (``validate_destination``, ADR 0065)
and the fixed push service host allowlist (``PUSH_SERVICE_HOST_SUFFIXES``)
and checks the browser's keys (RFC 8291). Any refusal is one
``InvalidSubscription`` with fixed text: never the URL or a key.

The same browser registering again (the same endpoint, found by its keyed
hash) updates its row, and a second Account on that browser takes it
over. An Account keeps at most ``PUSH_SUBSCRIPTIONS_PER_ACCOUNT``; one
more deletes the least recently registered. The row is linked to the
session that registered it: signing out of that device, or the player
ending that session from the session list, deletes it
(``delete_for_sessions``); a session that only times out leaves it, and
the sweep deletes it once unused for ``PUSH_SUBSCRIPTION_UNUSED_DAYS``.
"""

import logging
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING

from allauth.usersessions.models import UserSession
from cryptography.hazmat.primitives.asymmetric import ec
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from apps.notifications.models import PushSubscription, endpoint_hash
from apps.notifications.vapid import b64url, b64url_decode
from apps.outbound_http.client import (
    Destination,
    OutboundHTTPError,
    validate_destination,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

logger = logging.getLogger(__name__)

# Longer endpoints are refused before any check.
ENDPOINT_MAX_LENGTH = 2048
# RFC 8291: the receiver's key is an uncompressed P-256 point, and the
# authentication secret is 16 bytes.
P256DH_LENGTH = 65
AUTH_LENGTH = 16
_KEY_TEXT_MAX_LENGTH = 128


class InvalidSubscription(Exception):
    """The subscription was refused. The text is fixed."""

    def __init__(self) -> None:
        super().__init__("The push subscription is not valid.")


def _public_destination(url: str) -> Destination:
    """The outbound client's registration check (a seam tests replace)."""
    return validate_destination(url)


def host_allowed(host: str) -> bool:
    """True when ``host`` is a push service host or a subdomain of one."""
    host = host.lower()
    return any(
        host == suffix or host.endswith(f".{suffix}")
        for suffix in settings.PUSH_SERVICE_HOST_SUFFIXES
    )


def check_endpoint(endpoint: object) -> str:
    """The endpoint, when the client and the allowlist allow it."""
    if not isinstance(endpoint, str) or not 0 < len(endpoint) <= ENDPOINT_MAX_LENGTH:
        raise InvalidSubscription
    try:
        destination = _public_destination(endpoint)
    except (OutboundHTTPError, ValueError):
        raise InvalidSubscription from None
    if not host_allowed(destination.host):
        raise InvalidSubscription
    return endpoint


def _decoded(text: object, length: int) -> bytes:
    if not isinstance(text, str) or len(text) > _KEY_TEXT_MAX_LENGTH:
        raise InvalidSubscription
    try:
        raw = b64url_decode(text)
    except ValueError:
        raise InvalidSubscription from None
    if len(raw) != length:
        raise InvalidSubscription
    return raw


def check_keys(p256dh: object, auth: object) -> tuple[str, str]:
    """The browser's keys as unpadded urlsafe base64, when they are valid."""
    point = _decoded(p256dh, P256DH_LENGTH)
    secret = _decoded(auth, AUTH_LENGTH)
    if point[0] != 0x04:
        raise InvalidSubscription
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    except ValueError:
        raise InvalidSubscription from None
    return b64url(point), b64url(secret)


def register(
    account: "_User",
    *,
    endpoint: object,
    p256dh: object,
    auth: object,
    session_key: str | None,
) -> PushSubscription:
    """Store or refresh the browser's subscription for ``account``.

    ``session_key`` is the request's session; its ``UserSession`` row (the
    Account's own) is linked so signing out of the device deletes it. A
    session with no such row (one from before user sessions, a test
    login) stores the subscription unlinked. Raises
    ``InvalidSubscription`` before any write. Returns the stored row.

    No session row is locked during the registration. A session ends
    (sign-out, the session list, a password change or reset) by deleting
    its rows first (the Django session and the ``UserSession``), then the
    subscriptions linked to that ``UserSession`` id, in one transaction.
    After this registration commits, ``_recheck`` (``on_commit``, so also
    inside an outer transaction) looks at the session once more with
    ``FOR SHARE``, which waits for an ending transaction that has deleted
    the row but not committed, and deletes the new row when the session
    is gone. Every interleaving ends with no subscription for an ended
    session:

    - The ending path's subscription delete sees the committed row: it
      deletes it.
    - It does not, so its session delete came before this commit: the
      re-check waits for the ending commit if needed, finds the session
      gone, and deletes the row.
    - The re-check finds the session still there: the ending path's
      deletes all come after this commit, so its subscription delete
      sees the row.
    - The registration read no ``UserSession`` row because an ending
      path had already committed: that path also deleted the Django
      session, so the re-check of the Django session finds it gone.

    The re-check holds one share lock in its own short transaction and
    releases it before deleting, so it can form no lock cycle with the
    ending paths, Account deletion, or the sweeps.
    """
    endpoint = check_endpoint(endpoint)
    p256dh_text, auth_text = check_keys(p256dh, auth)
    digest = endpoint_hash(endpoint)
    now = timezone.now()
    with transaction.atomic():
        # FOR NO KEY UPDATE, first: two registrations of the Account wait
        # for each other, so the limit holds, and Account deletion (FOR
        # UPDATE) and this never interleave.
        if not (
            get_user_model()
            .objects.select_for_update(no_key=True)
            .filter(pk=account.pk, is_active=True)
            .exists()
        ):
            raise InvalidSubscription
        session_pk = (
            UserSession.objects.filter(user_id=account.pk, session_key=session_key)
            .order_by("pk")
            .values_list("pk", flat=True)
            .first()
            if session_key
            else None
        )
        values = {
            "account_id": account.pk,
            "session_id": session_pk,
            "endpoint": endpoint,
            "p256dh": p256dh_text,
            "auth": auth_text,
            "last_used_at": now,
        }
        row = _upsert(digest, values, now)
        _trim(account.pk)
        if session_key:
            transaction.on_commit(
                partial(_recheck, row.pk, account.pk, session_pk, session_key)
            )
    return row


def _recheck(
    row_pk: int, account_id: int, session_pk: int | None, session_key: str
) -> None:
    """Delete the row just registered when its session ended meanwhile.

    A failure is logged with the row id and the error class only: the
    registration has committed, and the session's own end still deletes
    a linked row.
    """
    try:
        if session_pk is not None:
            gone = not _exists_for_share(UserSession._meta.db_table, "id", session_pk)
            linked = {"session_id": session_pk}
        else:
            gone = not _exists_for_share(
                Session._meta.db_table, "session_key", session_key
            )
            linked = {"session_id__isnull": True}
        if gone:
            PushSubscription.objects.filter(
                pk=row_pk, account_id=account_id, **linked
            ).delete()
    except DatabaseError as exc:
        logger.warning(
            "Could not re-check the session of push subscription %s (%s).",
            row_pk,
            type(exc).__name__,
        )


def _exists_for_share(table: str, column: str, value: int | str) -> bool:
    """True when the row exists, after waiting for any transaction that has
    deleted it but not committed (``FOR SHARE``, in its own transaction)."""
    quote = connection.ops.quote_name
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            f"SELECT 1 FROM {quote(table)} WHERE {quote(column)} = %s FOR SHARE",  # noqa: S608 - callers pass a model's table and a fixed column
            [value],
        )
        return cursor.fetchone() is not None


def _upsert(digest: str, values: dict[str, object], now: datetime) -> PushSubscription:
    """Update the browser's row, or insert one. Losing an insert race to
    the same browser reads the winner's row; when that row is already
    gone again (a sign-out, a 410), the insert is tried once more."""
    for _attempt in range(2):
        row = (
            PushSubscription.objects.select_for_update()
            .filter(endpoint_hash=digest)
            .first()
        )
        if row is not None:
            _update(row, values)
            return row
        try:
            with transaction.atomic():
                created: PushSubscription = PushSubscription.objects.create(
                    endpoint_hash=digest, created_at=now, **values
                )
                return created
        except IntegrityError:
            continue
    raise InvalidSubscription


def _update(row: PushSubscription, values: dict[str, object]) -> None:
    """Refresh ``row`` from a new registration. Another Account taking the
    browser over starts the row afresh, so the first Account's
    ``created_at`` never shows in the second's data export."""
    if row.account_id != values["account_id"]:
        row.created_at = values["last_used_at"]  # type: ignore[assignment]
    for name, value in values.items():
        setattr(row, name, value)
    row.save(
        update_fields=[
            "account",
            "session",
            "endpoint",
            "p256dh",
            "auth",
            "created_at",
            "last_used_at",
        ]
    )


def _trim(account_id: int) -> None:
    """Delete the Account's subscriptions beyond the most recently used."""
    beyond = list(
        PushSubscription.objects.filter(account_id=account_id)
        .order_by("-last_used_at", "-pk")
        .values_list("pk", flat=True)[settings.PUSH_SUBSCRIPTIONS_PER_ACCOUNT :]
    )
    if beyond:
        PushSubscription.objects.filter(pk__in=beyond).delete()


def remove(account: "_User", endpoint: object) -> None:
    """Delete ``account``'s subscription for ``endpoint``, if it has one."""
    if not isinstance(endpoint, str) or len(endpoint) > ENDPOINT_MAX_LENGTH:
        return
    PushSubscription.objects.filter(
        account_id=account.pk, endpoint_hash=endpoint_hash(endpoint)
    ).delete()


def delete_for_sessions(session_pks: list[int]) -> None:
    """Delete the subscriptions linked to these ``UserSession`` ids: signing
    out of that device, the player ending that session from the session
    list, or a password change or reset ending it. Call it after the
    sessions' rows are deleted, in the same transaction (see
    ``register``). Not called when a session only times out, which keeps
    them."""
    if session_pks:
        PushSubscription.objects.filter(session_id__in=session_pks).delete()


def follow_session_key(
    account_id: int, old_key: str | None, new_key: str | None
) -> None:
    """Keep the device's subscriptions linked when its session key changes.

    A password change cycles the session key, and allauth makes a new
    ``UserSession`` row for the new key; the old row is then ended with
    the other sessions. The subscriptions the old key registered move to
    the new row first, so signing out of the device still deletes them.
    """
    if not old_key or not new_key or old_key == new_key:
        return
    sessions = dict(
        UserSession.objects.filter(
            user_id=account_id, session_key__in=[old_key, new_key]
        ).values_list("session_key", "pk")
    )
    if old_key not in sessions or new_key not in sessions:
        return
    PushSubscription.objects.filter(
        account_id=account_id, session_id=sessions[old_key]
    ).update(session_id=sessions[new_key])
