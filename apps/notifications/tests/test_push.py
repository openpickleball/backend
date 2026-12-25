"""Sending web push (issue #369, ADR 0075 items 8 to 11).

Every POST goes to the root conftest's fake push service: no real host
is resolved or contacted. Receiver keys are generated per test. The only
fixed keys are RFC 8291 Appendix A's public example values, which are
no working key for any service. Made-up data only.
"""

import base64
import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import http_ece
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.test import override_settings
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.exports.models import DataExport
from apps.matches.tests.factories import MatchFactory
from apps.notifications import push, tasks
from apps.notifications.models import (
    NotificationKind,
    PushSubscription,
    endpoint_hash,
)
from apps.notifications.services import notify
from apps.notifications.tests.push_service import FakePushService
from apps.notifications.vapid import public_key
from apps.outbound_http.client import (
    DestinationRefused,
    FailureReason,
    OutboundRequestFailed,
    OutboundResponse,
    RefusalReason,
    ResponseHeaders,
)
from config.celery import app as celery_app

pytestmark = pytest.mark.django_db

ENDPOINT = "https://fcm.googleapis.com/fcm/send/made-up-vexmoor-device"


@pytest.fixture(autouse=True)
def eager_retries() -> Iterator[None]:
    """Run a task's retries in the test, as a worker would run them later.

    Tasks run eagerly with errors propagated (the test overrides), and an
    eager retry is a ``Retry`` error then. Without propagation, Celery
    applies the retry at once, so a test sees each attempt.
    """
    before = celery_app.conf.task_eager_propagates
    celery_app.conf.task_eager_propagates = False
    yield
    celery_app.conf.task_eager_propagates = before


def _d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class Device:
    """A made-up browser: its receiver key and auth secret."""

    def __init__(self, endpoint: str = ENDPOINT) -> None:
        self.endpoint = endpoint
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.auth = bytes(range(16))

    @property
    def p256dh(self) -> str:
        return _e(
            self.key.public_key().public_bytes(
                Encoding.X962, PublicFormat.UncompressedPoint
            )
        )

    def subscribe(self, account: Any) -> PushSubscription:
        row: PushSubscription = PushSubscription.objects.create(
            account=account,
            endpoint=self.endpoint,
            endpoint_hash=endpoint_hash(self.endpoint),
            p256dh=self.p256dh,
            auth=_e(self.auth),
        )
        return row

    def read(self, body: bytes) -> dict[str, str]:
        plain = http_ece.decrypt(
            body, private_key=self.key, auth_secret=self.auth, version="aes128gcm"
        )
        loaded: dict[str, str] = json.loads(plain)
        return loaded


def _match_notices(account: Any, count: int) -> list[int]:
    return notify(
        account,
        NotificationKind.MATCH_RECORDED,
        matches=[MatchFactory.create() for _ in range(count)],
    )


# Encryption and the VAPID header


def test_encryption_matches_rfc_8291_appendix_a() -> None:
    # RFC 8291, Appendix A: public example values, not working keys.
    sender = ec.derive_private_key(
        int.from_bytes(_d("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"),
        ec.SECP256R1(),
    )

    body = push.encrypt(
        b"When I grow up, I want to be a watermelon",
        p256dh="BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
        auth="BTBZMqHH6r4Tts7J_aSIgg",
        salt=_d("DGv6ra1nlYgDCS1FRnbzlw"),
        sender=sender,
    )

    assert _e(body) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6"
        "e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3o"
        "ZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
    )


def test_each_push_uses_a_new_sender_key_and_salt() -> None:
    device = Device()
    first = push.encrypt(b"{}", p256dh=device.p256dh, auth=_e(device.auth))
    second = push.encrypt(b"{}", p256dh=device.p256dh, auth=_e(device.auth))

    assert first[:16] != second[:16]
    assert first[21:86] != second[21:86]
    assert device.read(first) == {}


def test_the_vapid_header_is_an_es256_jwt_for_the_endpoints_origin(
    settings: Any,
) -> None:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

    value = push.vapid_authorization(ENDPOINT, now=now)

    assert value.startswith("vapid t=")
    token, k = value.removeprefix("vapid t=").split(", k=")
    assert k == public_key()
    point = _d(k)
    verifier = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    claims = jwt.decode(
        token,
        verifier,
        algorithms=["ES256"],
        audience="https://fcm.googleapis.com",
        options={"verify_exp": False},
    )
    assert claims == {
        "aud": "https://fcm.googleapis.com",
        "exp": int((now + timedelta(hours=12)).timestamp()),
        "sub": settings.VAPID_SUBJECT,
    }


# Sending


def test_one_push_per_device_for_several_notifications(
    push_service: FakePushService,
) -> None:
    account = UserFactory.create()
    phone, laptop = Device(ENDPOINT), Device(f"{ENDPOINT}-laptop")
    phone.subscribe(account)
    laptop.subscribe(account)

    tasks.send_push(_match_notices(account, 3))

    assert sorted(sent.url for sent in push_service.sent) == sorted(
        [phone.endpoint, laptop.endpoint]
    )
    for sent, device in (
        (next(s for s in push_service.sent if s.url == d.endpoint), d)
        for d in (phone, laptop)
    ):
        assert device.read(sent.body) == {
            "kind": "notifications",
            "url": "/notifications",
        }
        assert sent.headers["TTL"] == "86400"
        assert sent.headers["Urgency"] == "normal"
        assert sent.headers["Topic"] == "open-notices"
        assert sent.headers["Content-Encoding"] == "aes128gcm"
        assert sent.headers["Content-Type"] == "application/octet-stream"
        assert sent.headers["Authorization"].startswith("vapid t=")


def test_one_notification_names_its_kind_and_match(
    push_service: FakePushService,
) -> None:
    account = UserFactory.create()
    device = Device()
    device.subscribe(account)
    match = MatchFactory.create()

    tasks.send_push(notify(account, NotificationKind.MATCH_DISPUTED, matches=[match]))

    [sent] = push_service.sent
    assert device.read(sent.body) == {
        "kind": "match_disputed",
        "url": f"/matches/{match.public_code}",
    }


def test_the_export_push_opens_the_notifications(
    push_service: FakePushService,
) -> None:
    account = UserFactory.create()
    device = Device()
    device.subscribe(account)
    export = DataExport.objects.create(account=account)

    tasks.send_push(
        notify(account, NotificationKind.DATA_EXPORT_READY, data_export=export)
    )

    [sent] = push_service.sent
    assert device.read(sent.body) == {
        "kind": "data_export_ready",
        "url": "/notifications",
    }


def test_each_account_gets_only_its_own(push_service: FakePushService) -> None:
    mine, theirs = UserFactory.create(), UserFactory.create()
    my_device, their_device = Device(ENDPOINT), Device(f"{ENDPOINT}-theirs")
    my_device.subscribe(mine)
    their_device.subscribe(theirs)

    tasks.send_push(_match_notices(mine, 1) + _match_notices(theirs, 2))

    by_url = {sent.url: sent for sent in push_service.sent}
    assert set(by_url) == {my_device.endpoint, their_device.endpoint}
    assert my_device.read(by_url[ENDPOINT].body)["kind"] == "match_recorded"
    assert their_device.read(by_url[their_device.endpoint].body)["kind"] == (
        "notifications"
    )


def test_an_inactive_account_gets_no_push(push_service: FakePushService) -> None:
    account = UserFactory.create()
    Device().subscribe(account)
    ids = _match_notices(account, 1)
    account.is_active = False
    account.save(update_fields=["is_active"])

    tasks.send_push(ids)

    assert push_service.sent == []


@override_settings(VAPID_PRIVATE_KEY="", VAPID_SUBJECT="")
def test_with_push_off_nothing_is_sent(push_service: FakePushService) -> None:
    account = UserFactory.create()
    Device().subscribe(account)

    tasks.send_push(_match_notices(account, 1))

    assert push_service.sent == []


def test_a_host_no_longer_allowed_is_not_sent_to(
    push_service: FakePushService,
) -> None:
    account = UserFactory.create()
    row = Device().subscribe(account)

    with override_settings(PUSH_SERVICE_HOST_SUFFIXES=("web.push.apple.com",)):
        tasks.send_push(_match_notices(account, 1))

    assert push_service.sent == []
    assert PushSubscription.objects.filter(pk=row.pk).exists()


@pytest.mark.parametrize("status", [404, 410])
def test_a_gone_subscription_is_deleted(
    push_service: FakePushService, status: int
) -> None:
    account = UserFactory.create()
    Device().subscribe(account)
    push_service.answers = [status]

    tasks.send_push(_match_notices(account, 1))

    assert len(push_service.sent) == 1
    assert not PushSubscription.objects.exists()


@pytest.mark.parametrize("status", [400, 401, 403, 413])
def test_another_refusal_drops_the_push_and_keeps_the_subscription(
    push_service: FakePushService, status: int
) -> None:
    account = UserFactory.create()
    Device().subscribe(account)
    push_service.answers = [status]

    tasks.send_push(_match_notices(account, 1))

    assert len(push_service.sent) == 1
    assert PushSubscription.objects.exists()


@pytest.mark.parametrize(
    "failure",
    [
        500,
        503,
        429,
        OutboundRequestFailed(FailureReason.TIMEOUT),
        OutboundRequestFailed(FailureReason.CONNECTION),
    ],
)
def test_a_passing_failure_is_retried_then_sent(
    push_service: FakePushService, failure: Any
) -> None:
    account = UserFactory.create()
    device = Device()
    device.subscribe(account)
    other = Device(f"{ENDPOINT}-other")
    other.subscribe(account)
    push_service.answers = [failure, failure, 201, 201]

    tasks.send_push(_match_notices(account, 1))

    # The other device is not sent to again when one is retried.
    urls = [sent.url for sent in push_service.sent]
    assert len(urls) == 4
    assert sorted(set(urls)) == sorted([device.endpoint, other.endpoint])
    assert PushSubscription.objects.count() == 2


def test_retries_stop_after_three(push_service: FakePushService) -> None:
    account = UserFactory.create()
    Device().subscribe(account)
    push_service.answers = [500] * 10

    tasks.send_push(_match_notices(account, 1))

    assert len(push_service.sent) == 4
    assert PushSubscription.objects.exists()


def test_a_refused_address_is_not_retried(push_service: FakePushService) -> None:
    account = UserFactory.create()
    Device().subscribe(account)
    push_service.answers = [DestinationRefused(RefusalReason.ADDRESS)]

    tasks.send_push(_match_notices(account, 1))

    assert len(push_service.sent) == 1
    assert PushSubscription.objects.exists()


def test_logs_hold_no_endpoint_host_or_key(
    push_service: FakePushService, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="apps")
    account = UserFactory.create()
    device = Device()
    row = device.subscribe(account)
    push_service.answers = [500, 404]

    tasks.send_push(_match_notices(account, 1))

    text = caplog.text
    for secret in (ENDPOINT, "fcm.googleapis.com", "vexmoor", device.p256dh, row.auth):
        assert secret not in text
    assert str(row.pk) in text


# Retry timing


def test_the_retry_wait_grows_and_honors_retry_after() -> None:
    waits = [push.retry_countdown(retries, None) for retries in range(3)]
    assert waits[0] < waits[2]
    assert push.retry_countdown(0, "120") >= 120
    assert push.retry_countdown(0, "999999") <= push.MAX_RETRY_COUNTDOWN
    assert push.retry_countdown(0, "not a number") <= push.retry_countdown(2, None)
    later = timezone.now() + timedelta(seconds=300)
    http_date = later.strftime("%a, %d %b %Y %H:%M:%S GMT")
    assert 250 <= push.retry_countdown(0, http_date) <= push.MAX_RETRY_COUNTDOWN
    assert push.MAX_RETRY_COUNTDOWN < 3600


def test_the_retry_after_header_is_read(push_service: FakePushService) -> None:
    account = UserFactory.create()
    Device().subscribe(account)
    push_service.answers = [
        OutboundResponse(
            status=429, headers=ResponseHeaders({"Retry-After": "120"}), body=b""
        ),
        201,
    ]
    seen: list[int] = []
    original = tasks.deliver_push.retry

    def record(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["countdown"])
        return original(*args, **kwargs)

    tasks.deliver_push.retry = record  # type: ignore[method-assign]
    try:
        tasks.send_push(_match_notices(account, 1))
    finally:
        tasks.deliver_push.retry = original  # type: ignore[method-assign]

    assert len(seen) == 1
    assert seen[0] >= 120


def test_the_tasks_route_to_webhooks_within_their_limits() -> None:
    for task in (tasks.send_push, tasks.deliver_push):
        assert task.name.startswith("apps.notifications.tasks.")
        assert celery_app.amqp.router.route({}, task.name)["queue"].name == "webhooks"
        assert task.soft_time_limit is not None
        assert task.time_limit is not None
        assert 15 < task.soft_time_limit < task.time_limit < 3600
