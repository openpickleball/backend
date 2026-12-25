"""Sending one webhook event: the claim, the request, the record, and the
retries (#86, ADR 0136). Made-up data only."""

import json
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from email.utils import format_datetime
from typing import Any

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.utils import timezone

from apps.outbound_http.client import (
    DestinationRefused,
    FailureReason,
    OutboundRequestFailed,
    RefusalReason,
)
from apps.partners.approval import set_scope_set, suspend_application
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import approved_application, reviewer
from apps.platform_links import services as links
from apps.webhooks import delivery, services, tasks
from apps.webhooks.models import (
    DeliveryError,
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventStatus,
)
from apps.webhooks.signing import signed_request
from apps.webhooks.tests.builders import (
    endpoint_for,
    make_due,
    match_event,
    rating_event,
)
from apps.webhooks.tests.factories import (
    URL,
    URL_MARKER,
    WebhookDeliveryFactory,
)
from apps.webhooks.tests.receiver import Answer, FakeReceiver
from apps.webhooks.tests.resolver import uncounted

# Read before ``_no_jitter`` replaces it.
REAL_JITTER = delivery._jitter

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _no_jitter(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retry delays without their random part, unless a test sets it."""
    monkeypatch.setattr(delivery, "_jitter", lambda: 0.0)


def _try_again(event: WebhookEvent) -> None:
    make_due(event)
    tasks.deliver_event(event.pk)


def _wait_minutes(event: WebhookEvent) -> float:
    """How long until the event is due again, from its latest try."""
    event.refresh_from_db()
    assert event.next_attempt_at is not None
    latest = event.deliveries.latest("attempt")
    return (event.next_attempt_at - latest.started_at) / timedelta(minutes=1)


# One try


def test_an_event_is_sent_signed_and_recorded(webhook_receiver: FakeReceiver) -> None:
    event = match_event()

    tasks.deliver_event(event.pk)

    [sent] = webhook_receiver.requests
    assert sent.url == URL
    assert json.loads(sent.body) == event.payload
    at = datetime.fromtimestamp(
        int(sent.headers["webhook-timestamp"]), tz=timezone.get_current_timezone()
    )
    assert abs(timezone.now() - at) < timedelta(seconds=10)
    expected = signed_request(
        event.event_id, event.payload, [event.endpoint.secret], at=at
    )
    assert (sent.body, sent.headers) == (expected.body, expected.headers)

    event.refresh_from_db()
    assert event.status == WebhookEventStatus.DELIVERED
    assert event.attempts == 1
    assert event.finished_at is not None
    recorded = WebhookDelivery.objects.get()
    assert recorded.webhook_event == event
    assert recorded.event_id == event.event_id
    assert recorded.endpoint == event.endpoint
    assert recorded.event_type == event.event_type
    assert (recorded.attempt, recorded.status_code, recorded.error) == (1, 200, "")
    assert recorded.duration_ms is not None


def test_a_delivered_event_is_never_sent_again(webhook_receiver: FakeReceiver) -> None:
    event = match_event()

    tasks.deliver_event(event.pk)
    tasks.deliver_event(event.pk)

    assert len(webhook_receiver.requests) == 1


def test_a_missing_event_is_nothing_to_do(webhook_receiver: FakeReceiver) -> None:
    tasks.deliver_event(0)

    assert webhook_receiver.requests == []


def test_a_new_event_is_due_whatever_the_worker_clock_says(
    webhook_receiver: FakeReceiver,
) -> None:
    """The web process that wrote the row can be ahead of the worker."""
    event = match_event()
    WebhookEvent.objects.update(next_attempt_at=timezone.now() + timedelta(seconds=2))

    tasks.deliver_event(event.pk)

    assert len(webhook_receiver.requests) == 1


def test_an_event_waits_until_it_is_due(webhook_receiver: FakeReceiver) -> None:
    event = match_event()
    webhook_receiver.answers = [500]
    tasks.deliver_event(event.pk)
    WebhookEndpoint.objects.update(resting_until=None)

    tasks.deliver_event(event.pk)

    assert len(webhook_receiver.requests) == 1
    _try_again(event)
    assert len(webhook_receiver.requests) == 2


def test_the_post_goes_through_the_outbound_client_and_reads_no_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The root ``conftest.py`` replaces ``_post``; this is the real one."""
    from importlib import util

    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    spec = util.find_spec("apps.webhooks.delivery")
    assert spec is not None
    assert spec.loader is not None
    real = util.module_from_spec(spec)
    spec.loader.exec_module(real)
    monkeypatch.setattr(real, "request", lambda *a, **kw: calls.append((a, kw)))

    real._post(URL, {"webhook-id": "made-up"}, b"{}")

    assert calls == [
        (
            ("POST", URL),
            {
                "headers": {"webhook-id": "made-up"},
                "body": b"{}",
                "read_body": False,
                "allow_sandbox_receiver": True,
            },
        )
    ]


# Which answers are tried again


@pytest.mark.parametrize("status", [200, 201, 202, 204, 299])
def test_any_2xx_is_a_success(status: int, webhook_receiver: FakeReceiver) -> None:
    webhook_receiver.answers = [status]
    event = match_event()

    tasks.deliver_event(event.pk)

    event.refresh_from_db()
    assert event.status == WebhookEventStatus.DELIVERED
    assert WebhookDelivery.objects.get().status_code == status


@pytest.mark.parametrize("status", [103, 408, 425, 429, 500, 502, 503, 504, 599])
def test_an_answer_that_can_change_is_tried_again(
    status: int, webhook_receiver: FakeReceiver
) -> None:
    webhook_receiver.answers = [status]
    event = match_event()

    tasks.deliver_event(event.pk)

    assert _wait_minutes(event) == pytest.approx(1, abs=0.1)
    assert event.status == WebhookEventStatus.PENDING
    assert WebhookDelivery.objects.get().status_code == status
    _try_again(event)
    event.refresh_from_db()
    assert event.status == WebhookEventStatus.DELIVERED


@pytest.mark.parametrize(
    "status", [301, 302, 303, 307, 308, 400, 401, 403, 404, 405, 410, 413, 415, 422]
)
def test_a_refusal_or_a_redirect_is_not_tried_again(
    status: int, webhook_receiver: FakeReceiver
) -> None:
    webhook_receiver.answers = [(status, {"Location": "https://hooks.example.com/b"})]
    event = match_event()

    tasks.deliver_event(event.pk)
    _try_again(event)

    event.refresh_from_db()
    assert event.status == WebhookEventStatus.FAILED
    assert event.finished_at is not None
    assert [sent.url for sent in webhook_receiver.requests] == [URL]
    assert WebhookDelivery.objects.get().status_code == status
    # The receiver answered, so its other events need not wait.
    endpoint = WebhookEndpoint.objects.get()
    assert (endpoint.failures_in_a_row, endpoint.resting_until) == (0, None)


@pytest.mark.parametrize(
    ("raised", "error"),
    [
        (OutboundRequestFailed(FailureReason.TIMEOUT), DeliveryError.TIMEOUT),
        (OutboundRequestFailed(FailureReason.TLS), DeliveryError.TLS),
        (OutboundRequestFailed(FailureReason.CONNECTION), DeliveryError.CONNECTION),
        (OutboundRequestFailed(FailureReason.PROTOCOL), DeliveryError.PROTOCOL),
        (DestinationRefused(RefusalReason.DNS), DeliveryError.DNS),
        (SoftTimeLimitExceeded(), DeliveryError.TIMEOUT),
    ],
)
def test_no_answer_is_tried_again(
    raised: BaseException, error: str, webhook_receiver: FakeReceiver
) -> None:
    webhook_receiver.answers = [raised]
    event = match_event()

    tasks.deliver_event(event.pk)

    event.refresh_from_db()
    assert event.status == WebhookEventStatus.PENDING
    recorded = WebhookDelivery.objects.get()
    assert (recorded.status_code, recorded.error) == (None, error)
    assert recorded.duration_ms is not None
    _try_again(event)
    event.refresh_from_db()
    assert event.status == WebhookEventStatus.DELIVERED


@pytest.mark.parametrize(
    "raised",
    [
        *(
            DestinationRefused(reason)
            for reason in RefusalReason
            if reason != RefusalReason.DNS
        ),
        ValueError("made up"),
    ],
)
def test_a_url_open_may_not_use_is_not_tried_again(
    raised: BaseException, webhook_receiver: FakeReceiver
) -> None:
    webhook_receiver.answers = [raised]
    event = match_event()

    tasks.deliver_event(event.pk)

    event.refresh_from_db()
    assert event.status == WebhookEventStatus.FAILED
    recorded = WebhookDelivery.objects.get()
    assert (recorded.status_code, recorded.error) == (None, DeliveryError.REFUSED)


# The waits


def test_the_waits_grow_and_the_last_failure_ends_it(
    webhook_receiver: FakeReceiver,
) -> None:
    webhook_receiver.otherwise = 500
    event = match_event()

    tasks.deliver_event(event.pk)
    waits = []
    for _ in range(settings.WEBHOOK_MAX_ATTEMPTS - 1):
        waits.append(_wait_minutes(event))
        _try_again(event)

    assert waits == pytest.approx([1, 3, 9, 27, 81, 243, 720], abs=0.1)
    event.refresh_from_db()
    assert event.status == WebhookEventStatus.FAILED
    assert event.attempts == settings.WEBHOOK_MAX_ATTEMPTS == 8
    _try_again(event)
    assert len(webhook_receiver.requests) == 8
    # One record per try, and one event ID on all of them.
    assert list(
        WebhookDelivery.objects.order_by("attempt").values_list(
            "attempt", "status_code", "event_id"
        )
    ) == [(number, 500, event.event_id) for number in range(1, 9)]
    assert {sent.headers["webhook-id"] for sent in webhook_receiver.requests} == {
        str(event.event_id)
    }
    assert len({sent.body for sent in webhook_receiver.requests}) == 1


def test_the_random_part_only_makes_a_wait_longer(
    monkeypatch: pytest.MonkeyPatch, webhook_receiver: FakeReceiver
) -> None:
    parts = [REAL_JITTER() for _ in range(200)]
    assert min(parts) >= 0
    assert max(parts) <= 0.25
    assert len(set(parts)) > 1

    webhook_receiver.answers = [500]
    event = match_event()
    with monkeypatch.context() as longest:
        longest.setattr(delivery, "_jitter", lambda: 0.25)
        tasks.deliver_event(event.pk)
    assert _wait_minutes(event) == pytest.approx(1.25, abs=0.05)


@pytest.mark.parametrize(
    ("value", "minutes"),
    [
        ("600", 10),
        # Never shorter than OPEN's own wait, and never past the longest one.
        ("5", 1),
        ("0", 1),
        ("999999999999999999999999", 720),
        ("-600", 1),
        ("made up", 1),
        ("١٢٣٤", 1),
        ("", 1),
        ("Wed, 21 Oct 2015 07:28:00 GMT", 1),
        ("Wed, 99 Xxx 99999 99:99:99 GMT", 1),
    ],
)
@pytest.mark.parametrize("status", [429, 503])
def test_retry_after_can_only_make_a_wait_longer(
    status: int, value: str, minutes: float, webhook_receiver: FakeReceiver
) -> None:
    webhook_receiver.answers = [(status, {"Retry-After": value})]
    event = match_event()

    tasks.deliver_event(event.pk)

    assert _wait_minutes(event) == pytest.approx(minutes, abs=0.1)


def test_retry_after_can_be_a_date(webhook_receiver: FakeReceiver) -> None:
    from datetime import UTC

    at = datetime.now(UTC) + timedelta(minutes=20)
    webhook_receiver.answers = [
        (429, {"Retry-After": format_datetime(at, usegmt=True)})
    ]
    event = match_event()

    tasks.deliver_event(event.pk)

    assert _wait_minutes(event) == pytest.approx(20, abs=0.1)
    endpoint = WebhookEndpoint.objects.get()
    assert endpoint.resting_until is not None
    assert endpoint.resting_until - timezone.now() > timedelta(minutes=19)


def test_one_retry_after_rests_an_endpoint_for_an_hour_at_most(
    webhook_receiver: FakeReceiver,
) -> None:
    webhook_receiver.answers = [(503, {"Retry-After": "36000"})]
    event = match_event()

    tasks.deliver_event(event.pk)

    assert _wait_minutes(event) == pytest.approx(600, abs=0.1)
    endpoint = WebhookEndpoint.objects.get()
    assert endpoint.resting_until is not None
    assert endpoint.resting_until - timezone.now() < timedelta(minutes=61)


# One slow or dead receiver must not hold the worker


def test_a_failing_endpoint_rests_longer_each_time_and_others_go_on(
    webhook_receiver: FakeReceiver,
) -> None:
    webhook_receiver.otherwise = OutboundRequestFailed(FailureReason.TIMEOUT)
    endpoint = endpoint_for(approved_application())
    rests = []
    for _ in range(7):
        event = match_event(endpoint)
        tasks.deliver_event(event.pk)
        endpoint.refresh_from_db()
        assert endpoint.resting_until is not None
        started = event.deliveries.get().started_at
        rests.append((endpoint.resting_until - started) / timedelta(minutes=1))
        make_due(event)

    assert rests == pytest.approx([1, 2, 4, 8, 16, 30, 30], abs=0.1)
    assert endpoint.failures_in_a_row == 7

    # While it rests, its events wait and use up no try.
    WebhookEndpoint.objects.filter(pk=endpoint.pk).update(
        resting_until=timezone.now() + timedelta(minutes=1)
    )
    waiting = match_event(endpoint)
    tasks.deliver_event(waiting.pk)
    waiting.refresh_from_db()
    assert (waiting.status, waiting.attempts) == (WebhookEventStatus.PENDING, 0)
    assert len(webhook_receiver.requests) == 7

    webhook_receiver.otherwise = 200
    other = match_event()
    tasks.deliver_event(other.pk)
    assert len(webhook_receiver.requests) == 8

    # A success ends the rest and the count.
    _try_again(waiting)
    endpoint.refresh_from_db()
    assert (endpoint.failures_in_a_row, endpoint.resting_until) == (0, None)


def test_a_slow_endpoint_gets_only_its_share_of_a_minute(
    webhook_receiver: FakeReceiver,
) -> None:
    endpoint = endpoint_for(approved_application())
    now = timezone.now()
    for seconds_ago, duration in [(50, 14_000), (30, 14_000), (125, 60_000)]:
        done = match_event(endpoint)
        WebhookDeliveryFactory.create(
            webhook_event=done,
            started_at=now - timedelta(seconds=seconds_ago),
            duration_ms=duration,
            status_code=200,
        )
    first, second, third = (match_event(endpoint) for _ in range(3))
    tasks.deliver_event(first.pk)
    assert len(webhook_receiver.requests) == 1

    WebhookDelivery.objects.filter(webhook_event=first).update(duration_ms=2_000)
    tasks.deliver_event(second.pk)
    second.refresh_from_db()
    assert (second.status, second.attempts) == (WebhookEventStatus.PENDING, 0)
    assert len(webhook_receiver.requests) == 1

    tasks.deliver_event(match_event().pk)
    assert len(webhook_receiver.requests) == 2

    WebhookDelivery.objects.update(started_at=now - timedelta(seconds=125))
    tasks.deliver_event(third.pk)
    assert len(webhook_receiver.requests) == 3


# Read again for every try


def test_the_url_and_the_secrets_are_read_again_for_every_try(
    webhook_receiver: FakeReceiver,
) -> None:
    event = match_event()
    application, code = event.endpoint.application, event.endpoint.public_code
    old = event.endpoint.secret
    webhook_receiver.answers = [500]
    tasks.deliver_event(event.pk)

    rotated = services.rotate_secret(application, code)
    services.update_endpoint(
        application,
        code,
        url="https://hooks.example.com/new",
        before_lookup=uncounted,
    )
    _try_again(event)

    first, second = webhook_receiver.requests
    assert (first.url, second.url) == (URL, "https://hooks.example.com/new")
    assert len(first.headers["webhook-signature"].split(" ")) == 1
    at = datetime.fromtimestamp(
        int(second.headers["webhook-timestamp"]), tz=timezone.get_current_timezone()
    )
    expected = signed_request(
        event.event_id, event.payload, [rotated.secret, old], at=at
    )
    assert second.headers["webhook-signature"] == expected.headers["webhook-signature"]
    assert " " in second.headers["webhook-signature"]


def _remove_link(event: WebhookEvent) -> None:
    assert event.player is not None
    links.remove_player_link(event.endpoint.application, event.player.account)


def _suspend(event: WebhookEvent) -> None:
    suspend_application(
        event.endpoint.application, actor=reviewer(), reason="Made-up reason."
    )


def _turn_off(event: WebhookEvent) -> None:
    services.update_endpoint(
        event.endpoint.application,
        event.endpoint.public_code,
        active=False,
        before_lookup=uncounted,
    )


def _narrow(event: WebhookEvent) -> None:
    PartnerApplication.objects.filter(pk=event.endpoint.application_id).update(
        scope_set=""
    )


@pytest.mark.parametrize("tries_before", [0, 1])
@pytest.mark.parametrize("end", [_remove_link, _suspend, _turn_off, _narrow])
def test_an_event_the_application_may_no_longer_have_is_never_sent(
    end: Callable[[WebhookEvent], None],
    tries_before: int,
    webhook_receiver: FakeReceiver,
) -> None:
    webhook_receiver.otherwise = 500
    event = rating_event()
    for _ in range(tries_before):
        tasks.deliver_event(event.pk)

    end(event)
    _try_again(event)

    assert len(webhook_receiver.requests) == tries_before
    assert not WebhookEvent.objects.exists()
    # The tries that were made stay, and lead to nobody.
    tries = list(WebhookDelivery.objects.all())
    assert len(tries) == tries_before
    for made in tries:
        assert (made.webhook_event, made.status_code) == (None, 500)


@pytest.mark.parametrize("tries_before", [0, 1])
def test_a_waiting_match_event_is_dropped_after_narrowing_to_results_only(
    tries_before: int, webhook_receiver: FakeReceiver
) -> None:
    """Results only (#678) still reads the match, but holds no
    ``webhooks:manage``: the event is never sent, and the endpoint stays."""
    webhook_receiver.otherwise = 500
    event = match_event()
    for _ in range(tries_before):
        tasks.deliver_event(event.pk)
    application = event.endpoint.application
    PartnerApplication.objects.filter(pk=application.pk).update(
        requested_scope_set=ScopeSet.SUBMITTER
    )

    assert set_scope_set(
        application,
        actor=reviewer(),
        scope_set=ScopeSet.RESULTS_ONLY,
        reason="Made-up reason.",
    )
    _try_again(event)

    assert len(webhook_receiver.requests) == tries_before
    assert not WebhookEvent.objects.exists()
    endpoint = WebhookEndpoint.objects.get(pk=event.endpoint_id)
    assert endpoint.disabled_at is None


def test_a_match_taken_out_by_the_check_is_not_in_the_body_sent(
    webhook_receiver: FakeReceiver,
) -> None:
    """A rating event that named a match, whose application became read
    only between two tries."""
    endpoint = endpoint_for(approved_application())
    event = rating_event(endpoint)
    match = match_event(endpoint).match
    assert match is not None
    event.match = match
    event.payload["data"]["match"] = match.public_code
    event.save(update_fields=["match", "payload"])
    webhook_receiver.answers = [500]
    tasks.deliver_event(event.pk)

    PartnerApplication.objects.filter(pk=endpoint.application_id).update(
        scope_set=ScopeSet.READ_ONLY
    )
    _try_again(event)

    first, second = (json.loads(sent.body) for sent in webhook_receiver.requests)
    assert first["data"]["match"] == match.public_code
    assert second["data"]["match"] is None
    assert second["data"]["rating"] == 3.5


# Old events, and tries that never ended


def test_an_event_past_the_send_window_is_never_sent(
    webhook_receiver: FakeReceiver,
) -> None:
    window = timedelta(hours=settings.WEBHOOK_SEND_WINDOW_HOURS)
    old, young = match_event(), match_event()
    now = timezone.now()
    WebhookEvent.objects.filter(pk=old.pk).update(created_at=now - window)
    WebhookEvent.objects.filter(pk=young.pk).update(
        created_at=now - window + timedelta(minutes=1)
    )

    tasks.deliver_event(old.pk)
    tasks.deliver_event(young.pk)

    old.refresh_from_db()
    assert (old.status, old.attempts) == (WebhookEventStatus.EXPIRED, 0)
    assert [sent.headers["webhook-id"] for sent in webhook_receiver.requests] == [
        str(young.event_id)
    ]


def _killed(event: WebhookEvent, number: int) -> None:
    """A try whose worker was killed after the claim."""
    WebhookDeliveryFactory.create(webhook_event=event, attempt=number)
    WebhookEvent.objects.filter(pk=event.pk).update(
        attempts=number,
        next_attempt_at=timezone.now()
        + timedelta(seconds=settings.WEBHOOK_LEASE_SECONDS),
    )


def test_a_try_cut_short_is_sent_again_once_its_lease_ends(
    webhook_receiver: FakeReceiver,
) -> None:
    event = match_event()
    _killed(event, 1)
    tasks.deliver_event(event.pk)
    assert webhook_receiver.requests == []

    _try_again(event)

    assert len(webhook_receiver.requests) == 1
    assert list(
        WebhookDelivery.objects.order_by("attempt").values_list(
            "attempt", "status_code", "error"
        )
    ) == [(1, None, DeliveryError.INTERRUPTED), (2, 200, "")]


def test_an_event_whose_last_try_was_cut_short_has_failed(
    webhook_receiver: FakeReceiver,
) -> None:
    event = match_event()
    _killed(event, settings.WEBHOOK_MAX_ATTEMPTS)

    _try_again(event)

    event.refresh_from_db()
    assert event.status == WebhookEventStatus.FAILED
    assert webhook_receiver.requests == []
    assert WebhookDelivery.objects.get().error == DeliveryError.INTERRUPTED


def test_a_dropped_events_cut_short_try_still_gets_its_end() -> None:
    event = rating_event()
    _killed(event, 1)
    _remove_link(event)

    _try_again(event)

    recorded = WebhookDelivery.objects.get()
    assert recorded.webhook_event is None
    assert recorded.error == DeliveryError.INTERRUPTED


def test_a_claim_holds_the_event_for_the_length_of_the_lease(
    webhook_receiver: FakeReceiver,
) -> None:
    event = match_event()

    def during() -> Answer:
        event.refresh_from_db()
        assert event.attempts == 1
        assert event.next_attempt_at is not None
        left = event.next_attempt_at - timezone.now()
        assert timedelta(seconds=590) < left <= timedelta(seconds=600)
        # The same message again, while the first run sends.
        tasks.deliver_event(event.pk)
        return 200

    webhook_receiver.answers = [during]
    tasks.deliver_event(event.pk)

    assert len(webhook_receiver.requests) == 1


# What can change while a request runs


def _later_try(event: WebhookEvent, status: int) -> Callable[[], Answer]:
    """Let this try's lease end while it waits for its answer, and another
    run send the event and get ``status``."""

    def during() -> Answer:
        _try_again(event)
        return status

    return during


def test_a_late_success_counts_after_a_later_try_failed(
    webhook_receiver: FakeReceiver,
) -> None:
    event = match_event()
    webhook_receiver.answers = [_later_try(event, 200), 500]

    tasks.deliver_event(event.pk)

    event.refresh_from_db()
    assert event.status == WebhookEventStatus.DELIVERED
    assert list(
        WebhookDelivery.objects.order_by("attempt").values_list("status_code", "error")
    ) == [(200, ""), (500, "")]


@pytest.mark.parametrize("late", [400, 500])
@pytest.mark.parametrize(
    ("later", "status"),
    [(200, WebhookEventStatus.DELIVERED), (500, WebhookEventStatus.PENDING)],
)
def test_a_late_failure_does_not_undo_a_later_try(
    late: int, later: int, status: str, webhook_receiver: FakeReceiver
) -> None:
    event = match_event()
    webhook_receiver.answers = [_later_try(event, late), later]

    tasks.deliver_event(event.pk)

    event.refresh_from_db()
    assert (event.status, event.attempts) == (status, 2)


def test_an_endpoint_deleted_during_a_try_leaves_nothing(
    webhook_receiver: FakeReceiver,
) -> None:
    event = match_event()

    def during() -> Answer:
        services.delete_endpoint(event.endpoint.application, event.endpoint.public_code)
        return 200

    webhook_receiver.answers = [during]
    tasks.deliver_event(event.pk)

    assert not WebhookEvent.objects.exists()
    assert not WebhookDelivery.objects.exists()


def test_an_old_urls_failure_does_not_rest_the_new_one(
    webhook_receiver: FakeReceiver,
) -> None:
    event = match_event()

    def during() -> Answer:
        services.update_endpoint(
            event.endpoint.application,
            event.endpoint.public_code,
            url="https://hooks.example.com/fixed",
            before_lookup=uncounted,
        )
        return 500

    webhook_receiver.answers = [during]
    tasks.deliver_event(event.pk)

    endpoint = WebhookEndpoint.objects.get()
    assert (endpoint.failures_in_a_row, endpoint.resting_until) == (0, None)
    assert WebhookDelivery.objects.get().status_code == 500


# What is kept and logged


def test_no_log_line_or_record_holds_a_url_a_secret_or_a_body(
    webhook_receiver: FakeReceiver, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    answers: list[Answer] = [
        (500, {"Retry-After": URL_MARKER}),
        OutboundRequestFailed(FailureReason.TLS),
        DestinationRefused(RefusalReason.DNS),
        410,
    ]
    webhook_receiver.answers = list(answers)
    event = rating_event()
    assert event.player is not None
    tasks.deliver_event(event.pk)
    for _ in answers[1:]:
        _try_again(event)

    lines = [r.getMessage() for r in caplog.records if r.name == delivery.__name__]
    assert lines == [
        f"Webhook event {event.pk} try 1: retry (500).",
        f"Webhook event {event.pk} try 2: retry (tls).",
        f"Webhook event {event.pk} try 3: retry (dns).",
        f"Webhook event {event.pk} try 4: failed (410).",
    ]
    kept = "\n".join(
        [
            caplog.text,
            *(repr(vars(record)) for record in caplog.records),
            repr(list(WebhookDelivery.objects.values())),
        ]
    )
    signatures = {
        sent.headers["webhook-signature"] for sent in webhook_receiver.requests
    }
    assert len(webhook_receiver.requests) == 4
    for marker in (
        URL_MARKER,
        "hooks.example.com",
        event.endpoint.secret,
        event.endpoint.secret.removeprefix("whsec_"),
        event.player.public_code,
        *signatures,
    ):
        assert marker not in kept


def test_a_claimed_try_shows_no_secret_in_its_repr() -> None:
    """An error report can show the repr of a local."""
    event = rating_event()

    claimed = delivery._claim(event.pk)

    assert claimed is not None
    assert URL_MARKER not in repr(claimed)
    assert "v1," not in repr(claimed)
    assert "rating" not in repr(claimed)
