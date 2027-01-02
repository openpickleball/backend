"""The Delivery tab (#811, ADR 0165: OD3, OD4, OD8, OD21, OD26, OD32). Made-up data
only."""

import re
from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.charts.components import MAX_SERIES, Status, TimeChart
from apps.operations import delivery_records, registry, services
from apps.operations.dashboard import (
    Finding,
    Page,
    Runbook,
    View,
    build_page,
    draw_charts,
)
from apps.operations.models import DailySample, Sample
from apps.operations.registry import Metric
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS
from apps.operations.tests import webhook_records as records
from apps.operations.tests.dashboard_privacy import FRAGMENT, REFRESH, page_url
from apps.webhooks.models import DeliveryError, WebhookEventStatus

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 27, 12, 4, tzinfo=UTC)
SLOT = datetime(2026, 12, 27, 12, tzinfo=UTC)
TODAY = date(2026, 12, 27)
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
ACCOUNTS = "accounts.view_user"
ENDPOINTS = "webhooks.view_webhookendpoint"
DELIVERIES = "webhooks.view_webhookdelivery"

FACTS = {
    *("Emails waiting", "Oldest email", "Emails", "Webhook events"),
    *("Webhook events waiting", "Webhook endpoints"),
}
ENDPOINTS_ON = "Webhook endpoints that are on"
ENDPOINT_FACTS = {ENDPOINTS_ON, "Webhook endpoints turned off by OPEN"}
SECTIONS = {"Email budget", "Webhook tries"}
BY_GROUP = "Emails by group"
CHARTS = {
    *("emails-waiting", "oldest-email-age", "emails-ended", "email-send-waits"),
    *("emails-counted-today", "pushes-ended", "webhook-tries-by-result"),
    *("webhook-errors", "webhook-response-times", "webhook-events-waiting"),
    *("oldest-webhook-wait", "webhook-events-lost", "webhook-endpoints-in-trouble"),
    "oldest-due-webhook-event",
}
ENDPOINT_CHART = "webhook-endpoints-turned-off"
GROUP_CHART = "emails-sent-by-group"
GUARDED = (
    *("emails_by_group", "webhook_endpoints_on"),
    "webhook_endpoints_turned_off",
)


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch, settings: Any) -> Iterator[None]:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    settings.EMAIL_DAILY_BUDGET = 100
    settings.EMAIL_DIGEST_RESERVE = 20
    settings.EMAIL_BUDGET_WARNING_PERCENT = 80
    cache.clear()
    yield
    cache.clear()


def _staff(*permissions: str) -> User:
    account: User = UserFactory.create(is_staff=True)
    for permission in permissions:
        app_label, codename = permission.split(".")
        account.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )
    return User.objects.get(pk=account.pk)


def _page(user: User | None = None, time_range: TimeRange = TimeRange.DAY) -> Page:
    return build_page(View(user or _staff(), time_range, now=NOW), TABS, "delivery")


def _sample(metric: str, value: float, label: str = "", at: datetime = SLOT) -> None:
    Sample.objects.create(metric=metric, label=label, at=at, value=value)


def _daily(metric: str, day: date, values: Mapping[str, float] | None = None) -> None:
    """A row of each label of a metric: zero, or one of ``values``."""
    counts = dict.fromkeys(registry.get_metric(metric).labels, 0.0) | dict(values or {})
    DailySample.objects.bulk_create(
        DailySample(
            metric=metric,
            label=label,
            day=day,
            **dict.fromkeys(("minimum", "average", "maximum", "last", "total"), value),
            samples=1,
        )
        for label, value in counts.items()
    )


def _fact(title: str, user: User | None = None) -> str:
    [found] = [row.value.text for row in _page(user).facts if row.title == title]
    return found


def _judge() -> Finding:
    found = _page().finding
    assert found is not None
    return found


def _section(
    title: str, time_range: TimeRange = TimeRange.DAY, *permissions: str
) -> Any:
    page = _page(_staff(*permissions), time_range)
    [found] = [one for one in page.sections if one.title == title]
    return found


def _chart(chart_id: str, *permissions: str) -> TimeChart:
    [tab] = [tab for tab in TABS if tab.slug == "delivery"]
    [chart] = [one for one in tab.charts if one.id == chart_id]
    view = View(_staff(*permissions), TimeRange.WEEK, now=NOW)
    [drawn] = draw_charts([chart], view)
    assert drawn.available
    return drawn


def _lines(chart: TimeChart) -> dict[str, float | None]:
    """What each line shows for the hour before now, or for yesterday."""
    found = {}
    for one in chart.series:
        values = [point.value for point in one.points if point.value is not None]
        found[one.label] = values[-1] if values else None
    return found


def _down(*args: Any, **options: Any) -> Any:
    raise ConnectionError


# Who sees what (OD26)


def _parts(page: Page) -> tuple[set[str], set[str], set[str]]:
    return (
        {row.title for row in page.facts},
        {section.title for section in page.sections},
        {chart.id for chart in page.charts},
    )


def test_od26_each_permission_adds_its_own_parts() -> None:
    assert _parts(_page()) == (FACTS, SECTIONS, CHARTS)
    assert _parts(_page(_staff(DELIVERIES))) == (FACTS, SECTIONS, CHARTS)
    assert _parts(_page(_staff(ENDPOINTS))) == (
        FACTS | ENDPOINT_FACTS,
        SECTIONS,
        CHARTS | {ENDPOINT_CHART},
    )
    assert _parts(_page(_staff(ACCOUNTS))) == (
        FACTS,
        SECTIONS | {BY_GROUP},
        CHARTS | {GROUP_CHART},
    )


@pytest.fixture
def daily_reads(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """The metrics whose daily rows a page asked for."""
    asked: set[str] = set()
    read_slots, read_latest_days = services._read_slots, services.read_latest_days

    def slots(metrics: list[Metric], *args: Any) -> Any:
        asked.update(metric.name for metric in metrics)
        return read_slots(metrics, *args)

    def latest_days(names: Iterable[str], since: date) -> Any:
        asked.update(names := list(names))
        return read_latest_days(names, since)

    monkeypatch.setattr(services, "_read_slots", slots)
    monkeypatch.setattr(services, "read_latest_days", latest_days)
    return asked


@pytest.mark.parametrize("time_range", TimeRange)
def test_od32_all_staff_cannot_work_out_a_guarded_number(
    client: Client, time_range: TimeRange, daily_reads: set[str]
) -> None:
    """Not by a number, by a word, or by a read that shows in how long it takes."""
    for day in range(1, 3):
        _daily("emails_by_group", TODAY - day * DAY, {"account.sent": 4711})
    _daily("webhook_endpoints_on", TODAY, {"": 4712})
    _daily("webhook_endpoints_turned_off", TODAY, {"": 4713})
    # The page shows the address. The factory's holds a number that can match
    # the one looked for by chance (#953).
    client.force_login(UserFactory.create(is_staff=True, email="staff@example.org"))

    for slug in ("", "delivery"):
        for headers in ({}, FRAGMENT, REFRESH):
            response = client.get(page_url(slug, time_range), headers=headers)
            html = response.content.decode()
            assert "471" not in html.replace(",", "")
            for word in (
                *("by group", "endpoints that are on", "webhookdelivery"),
                "turned off by OPEN",
            ):
                assert word not in html
    assert daily_reads.isdisjoint(GUARDED)

    # Or the test above would prove nothing.
    client.force_login(_staff(ACCOUNTS, ENDPOINTS))
    client.get(page_url("delivery", time_range))
    assert daily_reads.issuperset(GUARDED)


def test_a_moderator_gets_the_list_and_a_superuser_everything(client: Client) -> None:
    moderator = _staff()
    moderator.groups.add(Group.objects.get(name="Moderator"))
    superuser: User = UserFactory.create(is_staff=True, is_superuser=True)

    assert _parts(_page(superuser)) == (
        FACTS | ENDPOINT_FACTS,
        SECTIONS | {BY_GROUP},
        CHARTS | {GROUP_CHART, ENDPOINT_CHART},
    )
    for user in (moderator, superuser):
        client.force_login(user)
        html = client.get(page_url("delivery")).content.decode()
        assert "webhookdelivery/?result=answer" in html


@pytest.mark.parametrize("slug", ["", "delivery"])
def test_no_webhook_row_is_counted_while_a_page_opens(
    client: Client, slug: str
) -> None:
    """OD8: deliveries are hourly at the finest, so nothing is counted live. The
    public status looks whether an event is late, and nothing more."""
    client.force_login(_staff(ACCOUNTS, ENDPOINTS, DELIVERIES))

    with CaptureQueriesContext(connection) as queries:
        assert client.get(page_url(slug)).status_code == 200

    read = [q["sql"] for q in queries if '"webhooks_webhook' in q["sql"]]
    assert len(read) == 1
    assert "LIMIT 1" in read[0]


# The status


def test_the_status_without_a_sample_of_the_budget() -> None:
    assert _judge() == Finding(Status.OK, "Emails and webhook events are on time.")


@pytest.mark.parametrize(("used", "warns"), [(79, False), (80, True), (1234, True)])
def test_the_budget_of_today_is_a_warning_from_its_percent_on(
    used: int, warns: bool
) -> None:
    _sample("emails_counted_today", used)

    found = _judge()

    if warns:
        assert found == Finding(
            Status.WARNING,
            f"{used:,} of 100 emails of today's budget are used.",
            Runbook.EMAIL_BUDGET,
        )
    else:
        assert found.status is Status.OK


def test_the_budget_of_yesterday_says_nothing_about_today() -> None:
    _sample("emails_counted_today", 100, at=datetime(2026, 12, 26, 23, tzinfo=UTC))

    assert _judge().status is Status.OK


@pytest.mark.parametrize("name", ["email", "webhook"])
def test_late_comes_before_the_budget(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    _sample("emails_counted_today", 100)
    target = f"apps.operations.delivery_health.{name}_status"
    monkeypatch.setattr(target, lambda: "delayed")

    assert _judge().status is Status.PROBLEM

    # A failed read hides neither, and a read that fails is not "on time".
    monkeypatch.setattr(target, _down)
    assert _judge().runbook == Runbook.EMAIL_BUDGET
    Sample.objects.all().delete()
    assert _judge().status is Status.UNAVAILABLE


def test_a_late_email_shows_when_the_samples_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "apps.operations.delivery_health.email_status", lambda: "delayed"
    )
    monkeypatch.setattr(services, "read_latest", _down)

    assert _judge() == Finding(Status.PROBLEM, "Emails are late.", Runbook.EMAILS_LATE)


def test_the_endpoints_of_partners_are_never_a_problem() -> None:
    _sample("webhook_endpoints_in_trouble", 9, "failing")
    _sample("webhook_endpoints_in_trouble", 9, "resting")
    _daily("webhook_endpoints_turned_off", TODAY, {"": 9})

    assert _judge() == Finding(Status.OK, "Emails and webhook events are on time.")


# The facts


def test_od21_a_missing_sample_is_unavailable_and_never_zero() -> None:
    for title in ("Webhook events waiting", "Webhook endpoints", *ENDPOINT_FACTS):
        assert _fact(title, _staff(ENDPOINTS)) == "unavailable"


def test_od21_an_old_sample_does_not_tell_of_now() -> None:
    _sample("webhook_events_waiting", 3, at=SLOT - 2 * HOUR)
    _sample("oldest_due_webhook_event", 3, at=SLOT - 2 * HOUR)
    _daily("webhook_endpoints_turned_off", TODAY - 2 * DAY, {"": 1})

    assert _fact("Webhook events waiting") == "unavailable"
    turned_off = _fact("Webhook endpoints turned off by OPEN", _staff(ENDPOINTS))
    assert turned_off == "unavailable"


@pytest.mark.parametrize(
    ("waiting", "wait", "text"),
    [
        (0, 0, "None"),
        (1234, 0, "1,234, each for a later try"),
        (5, 7200, "5, the oldest due for 2\xa0hours"),
        (5, 3, "5, the oldest due for less than a minute"),
    ],
)
def test_how_many_webhook_events_wait_and_for_how_long(
    waiting: int, wait: int, text: str
) -> None:
    _sample("webhook_events_waiting", waiting)
    _sample("oldest_due_webhook_event", wait)

    assert _fact("Webhook events waiting") == text


def test_the_state_of_the_webhook_endpoints() -> None:
    _sample("webhook_endpoints_in_trouble", 1234, "failing")
    _sample("webhook_endpoints_in_trouble", 2, "resting")
    _daily("webhook_endpoints_turned_off", TODAY, {"": 3})
    _daily("webhook_endpoints_on", TODAY - DAY, {"": 7})

    assert _fact("Webhook endpoints") == "1,234 failing, 2 resting"
    user = _staff(ENDPOINTS)
    assert _fact("Webhook endpoints turned off by OPEN", user) == "3 on 2026-12-27"
    assert _fact(ENDPOINTS_ON, user) == "7 on 2026-12-26"


# The budget


@pytest.mark.parametrize(
    ("used", "status"),
    [
        (0, Status.OK),
        (79, Status.OK),
        (80, Status.WARNING),
        (99, Status.WARNING),
        (100, Status.PROBLEM),
        (130, Status.PROBLEM),
    ],
)
def test_the_meter_of_the_budget(used: int, status: Status) -> None:
    _sample("emails_counted_today", used)

    context = _section("Email budget").context

    meter = context["meter"]
    assert (meter.value, meter.limit, meter.status) == (used, 100, status)
    assert context["hour"] == "2026-12-27 12:00 UTC"
    # The share of the digests, and what is kept for the other emails.
    assert (context["waits_from"], context["reserve"]) == (80, 20)


def test_a_count_from_before_midnight_is_not_the_one_of_today(client: Client) -> None:
    _sample("emails_counted_today", 77, at=datetime(2026, 12, 26, 23, tzinfo=UTC))
    client.force_login(_staff())

    assert _section("Email budget").context["meter"] is None
    html = client.get(page_url("delivery")).content.decode()
    assert "The emails of today are not counted yet." in html


# The emails by group


def test_od32_the_groups_are_of_whole_days(client: Client) -> None:
    _daily("emails_by_group", TODAY - DAY, {"account.sent": 1234, "match.failed": 2})
    _daily("emails_by_group", TODAY - 3 * DAY, {"account.sent": 1})

    context = _section(BY_GROUP, TimeRange.WEEK, ACCOUNTS).context

    assert context["rows"] == [
        ("Accounts", "1,235", "0", "0"),
        ("Matches and ratings", "0", "0", "2"),
        ("Organizers and Clubs", "0", "0", "0"),
        ("Other", "0", "0", "0"),
    ]
    assert context["period"] == "2026-12-20 to 2026-12-26"
    assert context["missing"] == 5
    client.force_login(_staff(ACCOUNTS))
    html = client.get(page_url("delivery", TimeRange.WEEK)).content.decode()
    assert "5 of these days are not counted" in html


def test_no_day_is_counted_yet(client: Client) -> None:
    assert _section(BY_GROUP, TimeRange.DAY, ACCOUNTS).context["rows"] == []
    client.force_login(_staff(ACCOUNTS))
    html = client.get(page_url("delivery")).content.decode()
    assert "No day of this time range is counted yet." in html


# The webhook tries


def _an_hour_of_tries() -> None:
    at = SLOT - HOUR
    for label in delivery_records.TRY_RESULTS:
        _sample("webhook_tries", 1234 if label == "delivered" else 0, label, at)
    _sample("webhook_retries", 3, at=at)
    _sample("webhook_events_lost", 1, "failed", at)
    _sample("webhook_events_lost", 2, "expired", at)


def test_the_tries_by_result_with_the_retries_and_the_lost_events() -> None:
    _an_hour_of_tries()

    context = _section("Webhook tries").context

    assert len(context["results"]) == len(delivery_records.TRY_RESULTS)
    assert context["results"][0] == ("Delivered", "1,234")
    assert context["retries"] == "3"
    [failed, expired] = context["lost"]
    assert failed[1] == "1"
    assert expired == ("Not sent within 72 hours", "2")


def test_without_a_stored_hour_there_is_no_table_of_zeros(client: Client) -> None:
    client.force_login(_staff())
    html = client.get(page_url("delivery")).content.decode()

    assert "No hour of this time range is stored yet." in html


def test_the_links_open_the_list_with_the_filter_set(client: Client) -> None:
    of = records.event()
    records.tried(of, NOW, status_code=500)
    records.tried(of, NOW, error=DeliveryError.TLS)
    records.tried(records.ended(WebhookEventStatus.FAILED, NOW), NOW, status_code=200)
    records.tried(records.ended(WebhookEventStatus.EXPIRED, NOW), NOW, status_code=200)
    user = _staff(DELIVERIES)
    links = _section("Webhook tries", TimeRange.DAY, DELIVERIES).context["links"]
    client.force_login(user)

    hrefs = [link.href.partition("?")[2] for link in links]
    assert hrefs == [
        *("result=answer", "result=no_answer", "status=failed", "status=expired"),
    ]
    for link in links:
        response = client.get(link.href)
        assert response.status_code == 200
        assert response.context["cl"].result_count == 1
        name, _, value = link.href.partition("?")[2].partition("=")
        [spec] = [
            one
            for one in response.context["cl"].filter_specs
            if getattr(one, "parameter_name", "") == name
        ]
        assert spec.value() == value


def test_only_who_may_open_the_list_gets_a_link(client: Client) -> None:
    assert _section("Webhook tries").context["links"] == []
    client.force_login(_staff())
    html = client.get(page_url("delivery")).content.decode()
    assert "past 30 days" not in html

    client.force_login(_staff(DELIVERIES))
    html = client.get(page_url("delivery")).content.decode()
    assert "The list has the tries of the past 30 days, not only of" in html


# The charts


def test_od3_no_chart_or_link_names_a_partner(client: Client) -> None:
    of = records.event()
    records.tried(of, NOW, status_code=500)
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))

    html = client.get(page_url("delivery")).content.decode()

    for name in (of.endpoint.public_code, of.endpoint.application.client_id):
        assert name not in html
    assert not re.search(r"[?&;](endpoint|application|event_type)=", html)


@pytest.mark.parametrize(
    ("chart_id", "limit"),
    [
        ("oldest-email-age", 600),
        ("email-send-waits", 600),
        ("oldest-webhook-wait", 700),
        ("emails-counted-today", 100),
    ],
)
def test_the_lines_of_the_limits_are_those_of_the_settings(
    settings: Any, chart_id: str, limit: int
) -> None:
    settings.OPEN_EMAIL_DELAY_THRESHOLD_SECONDS = 600
    settings.OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS = 700

    threshold = _chart(chart_id).threshold

    assert threshold is not None
    assert threshold.value == limit


def test_each_result_of_a_try_is_in_one_line_of_each_chart() -> None:
    for place, label in enumerate(delivery_records.TRY_RESULTS):
        _sample("webhook_tries", 2**place, label, SLOT - HOUR)
    everything = 2 ** len(delivery_records.TRY_RESULTS) - 1

    tries = _lines(_chart("webhook-tries-by-result"))
    errors = _lines(_chart("webhook-errors"))

    assert len(tries) == 4
    assert sum(value or 0 for value in tries.values()) == everything
    assert tries["Delivered"] == 1
    assert len(errors) <= MAX_SERIES
    assert sum(value or 0 for value in errors.values()) == everything - 1


def test_od30_the_times_are_percentiles_of_the_counts() -> None:
    for label in registry.get_metric("email_send_waits").labels:
        count = 10 if label == "to_5000ms" else 0
        _sample("email_send_waits", count, label, SLOT - HOUR)
    for label in registry.get_metric("webhook_try_times").labels:
        count = 10 if label == "to_100ms" else 0
        _sample("webhook_try_times", count, label, SLOT - HOUR)

    assert _lines(_chart("email-send-waits")) == {
        "about p50": pytest.approx(2.5),
        "about p95": pytest.approx(4.75),
    }
    assert _lines(_chart("webhook-response-times")) == {
        "about p50": pytest.approx(0.075),
        "about p95": pytest.approx(0.0975),
    }


def test_the_emails_sent_of_each_group() -> None:
    _daily(
        "emails_by_group",
        TODAY - DAY,
        {"account.sent": 1, "account.retried": 50, "organizer.sent": 3},
    )

    assert _lines(_chart(GROUP_CHART, ACCOUNTS)) == {
        "Accounts": 1,
        "Matches and ratings": 0,
        "Organizers and Clubs": 3,
        "Other": 0,
    }


@pytest.mark.parametrize(
    ("chart_id", "metric", "labels"),
    [
        ("emails-ended", "emails_ended", ["Sent", "Tried again", "Given up"]),
        (
            "pushes-ended",
            "pushes_ended",
            ["Sent", "Tried again", "Given up", "Subscription expired"],
        ),
        ("webhook-events-lost", "webhook_events_lost", ["OPEN gave up", "Too old"]),
        (
            "webhook-endpoints-in-trouble",
            "webhook_endpoints_in_trouble",
            ["Resting", "Failing"],
        ),
    ],
)
def test_the_names_of_the_lines(chart_id: str, metric: str, labels: list[str]) -> None:
    for place, label in enumerate(registry.get_metric(metric).labels):
        _sample(metric, place, label, SLOT - HOUR)

    assert _lines(_chart(chart_id)) == {
        label: place for place, label in enumerate(labels)
    }


@pytest.mark.parametrize("time_range", TimeRange)
def test_every_range_opens_without_and_with_history(
    client: Client, time_range: TimeRange
) -> None:
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))
    assert client.get(page_url("delivery", time_range)).status_code == 200

    _an_hour_of_tries()
    _daily("emails_by_group", TODAY - DAY, {"account.sent": 3})
    page = _page(
        UserFactory.create(is_staff=True, is_superuser=True), time_range=time_range
    )

    assert all(section.available for section in page.sections)
    assert all(chart.available for chart in page.charts)
