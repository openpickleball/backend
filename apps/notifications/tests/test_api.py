"""The notification and push subscription operations (issue #369, ADR 0075).

Made-up data and made-up endpoints only; the root conftest's fake push
service stands in for every push service, so nothing is resolved or sent.
"""

import base64
import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.usersessions.models import UserSession
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from apps.accounts.tests.factories import DEFAULT_PASSWORD, UserFactory
from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession, csrf_header
from apps.exports.models import DataExport
from apps.matches.tests.factories import MatchFactory
from apps.notifications.models import (
    Notification,
    NotificationKind,
    PushSubscription,
    endpoint_hash,
)
from apps.notifications.services import notify
from apps.notifications.tests.push_service import FakePushService
from config.throttling import FixedWindowThrottle

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("commit_after_each_request"),
]

LIST = "/api/v1/me/notifications"
READ_ALL = "/api/v1/me/notifications/read-all"
CONFIG = "/api/v1/push/config"
SUBSCRIPTIONS = "/api/v1/me/push-subscriptions"
NOW = 1_800_000_000.0
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
ENDPOINT = "https://fcm.googleapis.com/fcm/send/made-up-vexmoor-device"
BAD_SUBSCRIPTION = "The push subscription is not valid."


@pytest.fixture(autouse=True)
def _clean_cache(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    cache.clear()
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: NOW))
    yield
    cache.clear()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _receiver_keys() -> dict[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    point = key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    return {"p256dh": _b64(point), "auth": _b64(b"\x05" * 16)}


def _signed_in(base: str = APP, account: Any = None) -> tuple[HeadlessSession, Any]:
    account = account or UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    session = HeadlessSession(base)
    assert session.login(account.email, DEFAULT_PASSWORD).status_code == 200
    return session, account


def _headers(session: HeadlessSession) -> dict[str, str]:
    if session.base == BROWSER:
        return csrf_header(session.client)
    return {"X-Session-Token": session.token or ""}


def _get(session: HeadlessSession, path: str) -> Any:
    return session.client.get(path, headers=_headers(session))


def _send(session: HeadlessSession, method: str, path: str, data: Any = None) -> Any:
    return getattr(session.client, method)(
        path,
        json.dumps(data if data is not None else {}),
        content_type="application/json",
        headers=_headers(session),
    )


def _register(session: HeadlessSession, endpoint: str = ENDPOINT, **keys: str) -> Any:
    body = {
        "endpoint": endpoint,
        "expirationTime": None,
        "keys": {**_receiver_keys(), **keys},
    }
    return _send(session, "post", SUBSCRIPTIONS, body)


def _code(notification: Notification) -> str:
    assert notification.match is not None
    return str(notification.match.public_code)


def _notifications(account: Any, count: int) -> list[Notification]:
    matches = [MatchFactory.create() for _ in range(count)]
    ids = notify(account, NotificationKind.MATCH_RECORDED, matches=matches)
    return list(Notification.objects.filter(pk__in=ids).order_by("pk"))


# Sign-in


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", LIST),
        ("post", READ_ALL),
        ("post", f"{LIST}/{'a' * 32}/read"),
        ("get", CONFIG),
        ("post", SUBSCRIPTIONS),
        ("delete", SUBSCRIPTIONS),
    ],
)
def test_every_operation_needs_sign_in(client: Any, method: str, path: str) -> None:
    if method == "get":
        response = client.get(path)
    else:
        response = getattr(client, method)(path, "{}", content_type="application/json")

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


# The list


def test_the_list_is_the_accounts_own_newest_first() -> None:
    session, account = _signed_in()
    rows = _notifications(account, 3)
    for offset, row in enumerate(rows):
        Notification.objects.filter(pk=row.pk).update(
            created_at=timezone.now() - timedelta(minutes=10 - offset)
        )
    _notifications(UserFactory.create(), 2)

    response = _get(session, LIST)

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 3
    assert body["unread_count"] == 3
    codes = [item["match"] for item in body["items"]]
    assert codes == [_code(row) for row in reversed(rows)]
    item = body["items"][0]
    assert set(item) == {"handle", "kind", "match", "created_at", "read_at"}
    assert item["kind"] == "match_recorded"
    assert item["read_at"] is None
    assert len(item["handle"]) == 32
    assert item["handle"] != str(rows[-1].pk)
    assert all(c in "0123456789abcdef" for c in item["handle"])


def test_the_list_pages_with_limit_and_offset() -> None:
    session, account = _signed_in()
    _notifications(account, 5)

    body = _get(session, f"{LIST}?limit=2&offset=2").json()

    assert body["count"] == 5
    assert len(body["items"]) == 2


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "offset=-1"])
def test_a_bad_page_is_a_422(query: str) -> None:
    session, _account = _signed_in()

    assert _get(session, f"{LIST}?{query}").status_code == 422


def test_an_export_notification_names_no_match() -> None:
    session, account = _signed_in()
    export = DataExport.objects.create(account=account)
    notify(account, NotificationKind.DATA_EXPORT_READY, data_export=export)

    [item] = _get(session, LIST).json()["items"]

    assert item["kind"] == "data_export_ready"
    assert item["match"] is None


# Marking read


def test_marking_one_read_is_idempotent() -> None:
    session, account = _signed_in()
    first, second = _notifications(account, 2)
    handle = next(
        item["handle"]
        for item in _get(session, LIST).json()["items"]
        if item["match"] == _code(first)
    )

    response = _send(session, "post", f"{LIST}/{handle}/read")

    assert response.status_code == 204
    first.refresh_from_db()
    read_at = first.read_at
    assert read_at is not None
    assert _send(session, "post", f"{LIST}/{handle}/read").status_code == 204
    first.refresh_from_db()
    assert first.read_at == read_at
    second.refresh_from_db()
    assert second.read_at is None
    assert _get(session, LIST).json()["unread_count"] == 1


def test_another_accounts_handle_is_the_unknown_404() -> None:
    session, _account = _signed_in()
    other_session, other = _signed_in()
    [theirs] = _notifications(other, 1)
    [item] = _get(other_session, LIST).json()["items"]

    for handle in (item["handle"], "f" * 32, "not-a-handle", "A" * 32, "0" * 200):
        response = _send(session, "post", f"{LIST}/{handle}/read")
        assert response.status_code == 404
        assert response.json() == NOT_FOUND
    theirs.refresh_from_db()
    assert theirs.read_at is None


def test_marking_all_read_marks_only_the_accounts_own() -> None:
    session, account = _signed_in()
    _notifications(account, 3)
    [theirs] = _notifications(UserFactory.create(), 1)

    response = _send(session, "post", READ_ALL)

    assert response.status_code == 200
    assert response.json() == {"marked": 3}
    assert not Notification.objects.filter(account=account, read_at=None).exists()
    theirs.refresh_from_db()
    assert theirs.read_at is None
    assert _send(session, "post", READ_ALL).json() == {"marked": 0}


# Push config


def test_the_config_gives_the_public_key_of_the_private_key(settings: Any) -> None:
    session, _account = _signed_in()

    body = _get(session, CONFIG).json()

    raw = base64.urlsafe_b64decode(settings.VAPID_PRIVATE_KEY + "=")
    private = ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())
    expected = _b64(
        private.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    )
    assert body == {"enabled": True, "public_key": expected}
    assert "=" not in body["public_key"]


@override_settings(VAPID_PRIVATE_KEY="", VAPID_SUBJECT="")
def test_without_a_key_push_is_off() -> None:
    session, _account = _signed_in()

    assert _get(session, CONFIG).json() == {"enabled": False, "public_key": None}
    response = _register(session)
    assert response.status_code == 409
    assert response.json()["code"] == "push_off"
    assert response.json()["message"] == "Push notifications are off."
    assert not PushSubscription.objects.exists()


# Registering


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_registering_stores_the_subscription_for_this_session(base: str) -> None:
    session, account = _signed_in(base)
    keys = _receiver_keys()

    response = _send(
        session, "post", SUBSCRIPTIONS, {"endpoint": ENDPOINT, "keys": keys}
    )

    assert response.status_code == 204
    row = PushSubscription.objects.get()
    assert row.account_id == account.pk
    assert row.endpoint == ENDPOINT
    assert row.endpoint_hash == endpoint_hash(ENDPOINT)
    assert row.p256dh == keys["p256dh"]
    assert row.auth == keys["auth"]
    [user_session] = UserSession.objects.filter(user=account)
    assert row.session_id == user_session.pk


def test_registering_again_updates_the_same_row() -> None:
    session, _account = _signed_in()
    assert _register(session).status_code == 204
    row = PushSubscription.objects.get()
    PushSubscription.objects.filter(pk=row.pk).update(
        last_used_at=timezone.now() - timedelta(days=5)
    )
    keys = _receiver_keys()

    assert _register(session, **keys).status_code == 204

    again = PushSubscription.objects.get()
    assert again.pk == row.pk
    assert again.p256dh == keys["p256dh"]
    assert again.last_used_at > timezone.now() - timedelta(minutes=1)


def test_another_account_on_the_same_browser_takes_it_over() -> None:
    first, _first_account = _signed_in()
    second, second_account = _signed_in()
    assert _register(first).status_code == 204

    assert _register(second).status_code == 204

    row = PushSubscription.objects.get()
    assert row.account_id == second_account.pk
    [user_session] = UserSession.objects.filter(user=second_account)
    assert row.session_id == user_session.pk


@override_settings(PUSH_SUBSCRIPTIONS_PER_ACCOUNT=2)
def test_past_the_limit_the_least_recently_used_goes() -> None:
    session, account = _signed_in()
    for index in range(2):
        assert _register(session, f"{ENDPOINT}-{index}").status_code == 204
    PushSubscription.objects.filter(
        endpoint_hash=endpoint_hash(f"{ENDPOINT}-1")
    ).update(last_used_at=timezone.now() - timedelta(days=9))

    assert _register(session, f"{ENDPOINT}-2").status_code == 204

    kept = {row.endpoint for row in PushSubscription.objects.filter(account=account)}
    assert kept == {f"{ENDPOINT}-0", f"{ENDPOINT}-2"}


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://fcm.googleapis.com/fcm/send/abc",
        "https://updates.push.services.mozilla.com/wpush/v2/abc",
        "https://web.push.apple.com/abc",
        "https://wns2-par02p.notify.windows.com/w/?token=abc",
    ],
)
def test_each_push_service_host_is_allowed(endpoint: str) -> None:
    session, _account = _signed_in()

    assert _register(session, endpoint).status_code == 204


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://vexmoor.example.org/push/abc",
        "https://evilnotify.windows.com/vexmoor",
        "https://fcm.googleapis.com.vexmoor.example/abc",
        "http://fcm.googleapis.com/vexmoor",
        "https://user:pw@fcm.googleapis.com/vexmoor",
        "https://fcm.googleapis.com:8443/vexmoor",
        "https://private.fcm.googleapis.com/vexmoor",
        "https://fcm.googleapis.com/" + "vexmoor" * 300,
        "vexmoor",
        "",
    ],
)
def test_a_refused_endpoint_is_a_400_that_never_echoes_it(
    endpoint: str, push_service: FakePushService
) -> None:
    push_service.private_hosts.add("private.fcm.googleapis.com")
    session, _account = _signed_in()

    response = _register(session, endpoint)

    assert response.status_code == 400
    assert response.json() == {
        "code": "bad_request",
        "message": BAD_SUBSCRIPTION,
        "errors": [],
    }
    assert "vexmoor" not in response.content.decode()
    assert not PushSubscription.objects.exists()


@pytest.mark.parametrize(
    "keys",
    [
        {"p256dh": "vexmoor"},
        {"p256dh": _b64(b"\x04" + b"\x01" * 64)},
        {"p256dh": _b64(b"\x02" + b"\x01" * 32)},
        {"auth": _b64(b"\x05" * 15)},
        {"auth": "vexmoor!!"},
        {"auth": ""},
    ],
)
def test_bad_keys_are_a_400_that_never_echoes_them(keys: dict[str, str]) -> None:
    session, _account = _signed_in()

    response = _register(session, **keys)

    assert response.status_code == 400
    assert response.json()["message"] == BAD_SUBSCRIPTION
    assert "vexmoor" not in response.content.decode()
    assert not PushSubscription.objects.exists()


# Removing


def test_removing_deletes_only_the_accounts_own_row() -> None:
    session, _account = _signed_in()
    other, other_account = _signed_in()
    assert _register(other).status_code == 204

    response = _send(session, "delete", SUBSCRIPTIONS, {"endpoint": ENDPOINT})

    assert response.status_code == 204
    assert PushSubscription.objects.get().account_id == other_account.pk
    assert (
        _send(other, "delete", SUBSCRIPTIONS, {"endpoint": ENDPOINT}).status_code == 204
    )
    assert not PushSubscription.objects.exists()
