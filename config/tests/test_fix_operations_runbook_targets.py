"""A result that is not OK linked to no help, or to a section without any
(#806). Made-up data only."""

import re
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.charts.components import Status
from apps.operations.dashboard import View
from apps.operations.models import ReleaseMarker, Sample
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS
from apps.ratings.freshness import rating_freshness
from apps.ratings.models import RatingReplayRequest, ReplayReason
from config import data_stores, operations, request_counters, service_calls
from config.celery import HEARTBEAT_CACHE_KEY
from config.service_calls import Result, Service
from config.status_page_alert import LAST_CHECK_CACHE_KEY

pytestmark = pytest.mark.django_db

PAGE = "4-the-staff-operations-page"
CAUSES = "common-causes"
RELEASE = "a-release-is-not-complete"
CHECKS = "the-status-page-checks-stopped"
SECURITY = "sign-in-failures-or-refused-requests-spike"
SERVICES = "an-outside-service-is-failing"
WEB = "the-web-server-is-slow-failing-or-full"
STORES = "a-data-store-is-filling-up"
RUNBOOK_URL = "https://code.example.org/runbook.md"


@pytest.fixture(autouse=True)
def _clean_cache(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # The real ones are those of the whole server, other tests included.
    sessions = data_stores.PostgresSessions(4, 1, 2, 1, 0, 3, 22)
    monkeypatch.setattr(data_stores, "postgres_sessions", lambda: sessions)
    cache.clear()
    yield
    cache.clear()


def _down(*args: Any) -> Any:
    raise ConnectionError("made-up host and port")


def _set_up(state: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make one area not OK, in one way."""
    now = timezone.now()
    beat_age = 40 if state == "late heartbeat" else 3
    if state != "no heartbeat":
        cache.set(HEARTBEAT_CACHE_KEY, now - timedelta(minutes=beat_age))
    if state in ("long queue", "very long queue"):
        value = 1000 if state == "very long queue" else 100
        Sample.objects.create(metric="queue_length", label="email", at=now, value=value)
    if state in ("emails late", "both late"):
        monkeypatch.setattr(
            "apps.operations.delivery_health.email_status", lambda: "delayed"
        )
    if state in ("webhooks late", "both late"):
        monkeypatch.setattr(
            "apps.operations.delivery_health.webhook_status", lambda: "delayed"
        )
    if state == "email budget almost used":
        Sample.objects.create(metric="emails_counted_today", at=now, value=80)
    if state == "ratings late":
        request = RatingReplayRequest.objects.create(
            earliest_date=now.date(), reason=ReplayReason.VOID
        )
        RatingReplayRequest.objects.filter(pk=request.pk).update(
            created_at=now - timedelta(hours=2)
        )
        assert rating_freshness().status == "delayed"
    if state == "overdue question":
        Sample.objects.create(metric="moderator_questions_overdue", at=now, value=2)
    if state == "migration not applied":
        monkeypatch.setattr(operations, "unapplied_migrations", lambda: 2)
    if state in ("worker differs", "no worker release"):
        monkeypatch.setattr(django_settings, "SENTRY_RELEASE", "1.2.3")
    if state == "worker differs":
        ReleaseMarker.objects.create(kind="worker", value="1.2.2", at=now)
    if state in ("old status check", "no status check"):
        monkeypatch.setattr(django_settings, "STATUS_CHECKS_ALERT_ENABLED", True)
    if state == "old status check":
        cache.set(LAST_CHECK_CACHE_KEY, now - timedelta(minutes=100))
    if state == "valkey down":
        monkeypatch.setattr(operations, "_read_heartbeat", _down)
    if state in ("one failed call", "failing service"):
        monkeypatch.setattr(service_calls, "is_on", lambda service: True)
        for _ in range(3 if state == "failing service" else 1):
            service_calls.record(Service.EMAIL, Result.TIMEOUT)
    if state in ("many server errors", "a timeout"):
        request_counters._look(request_counters._here(), now.timestamp())
        request_counters.note("timeouts")
        if state == "many server errors":
            fields = [("result:app:5xx", 10)]
            request_counters._here().add(now.timestamp(), fields)
        request_counters.flush()
    if state in ("disk almost full", "disk filling up"):
        monkeypatch.setattr(django_settings, "OPERATIONS_POSTGRES_DISK_GIB", 1)
        share = 0.95 if state == "disk almost full" else 0.85
        monkeypatch.setattr(data_stores, "database_size", lambda: int(share * 2**30))
    if state == "no size":
        monkeypatch.setattr(data_stores, "database_size", _down)
    if state == "refusals spike":
        hour = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
        Sample.objects.create(metric="security_failed_sign_ins", at=hour, value=30)
    if state == "late bulk void":
        Sample.objects.create(metric="bulk_voids_open", label="late", at=now, value=1)
    if state == "failed":
        monkeypatch.setattr(operations, "_read_heartbeat", _down)
        monkeypatch.setattr(operations, "unapplied_migrations", _down)
        monkeypatch.setattr("apps.operations.services.read_samples", _down)
        monkeypatch.setattr("apps.operations.delivery_health.email_status", _down)
        monkeypatch.setattr("apps.operations.tabs.rating_freshness", _down)
        monkeypatch.setattr("apps.operations.services.read_latest", _down)


# Every way in which each judge does not say OK.
STATES = [
    ("requests", "many server errors", Status.PROBLEM, WEB),
    ("requests", "a timeout", Status.WARNING, WEB),
    ("requests", "nothing counted", Status.WARNING, WEB),
    ("requests", "failed", Status.UNAVAILABLE, PAGE),
    ("tasks", "late heartbeat", Status.PROBLEM, CAUSES),
    ("tasks", "very long queue", Status.PROBLEM, CAUSES),
    ("tasks", "long queue", Status.WARNING, CAUSES),
    ("tasks", "no heartbeat", Status.WARNING, PAGE),
    ("tasks", "failed", Status.UNAVAILABLE, PAGE),
    ("data-stores", "valkey down", Status.PROBLEM, CAUSES),
    ("data-stores", "disk almost full", Status.PROBLEM, STORES),
    ("data-stores", "disk filling up", Status.WARNING, STORES),
    ("data-stores", "no size", Status.UNAVAILABLE, PAGE),
    ("release", "migration not applied", Status.PROBLEM, RELEASE),
    ("release", "worker differs", Status.WARNING, RELEASE),
    ("release", "no worker release", Status.WARNING, RELEASE),
    ("release", "old status check", Status.WARNING, CHECKS),
    ("release", "no status check", Status.WARNING, CHECKS),
    ("release", "failed", Status.UNAVAILABLE, PAGE),
    ("delivery", "emails late", Status.PROBLEM, "emails-are-late"),
    ("delivery", "webhooks late", Status.PROBLEM, "webhook-events-arrive-late"),
    ("delivery", "both late", Status.PROBLEM, CAUSES),
    (
        "delivery",
        "email budget almost used",
        Status.WARNING,
        "email-budget-warnings",
    ),
    ("delivery", "failed", Status.UNAVAILABLE, PAGE),
    ("services", "failing service", Status.PROBLEM, SERVICES),
    ("services", "one failed call", Status.WARNING, SERVICES),
    ("services", "failed", Status.UNAVAILABLE, PAGE),
    ("security", "refusals spike", Status.WARNING, SECURITY),
    ("security", "failed", Status.UNAVAILABLE, PAGE),
    ("ratings", "ratings late", Status.PROBLEM, "ratings-are-late"),
    ("ratings", "failed", Status.UNAVAILABLE, PAGE),
    ("matches", "late bulk void", Status.WARNING, "a-bulk-void-stopped-partway"),
    ("matches", "no samples", Status.UNAVAILABLE, PAGE),
    ("matches", "failed", Status.UNAVAILABLE, PAGE),
    ("activity", "overdue question", Status.WARNING, PAGE),
    ("activity", "failed", Status.UNAVAILABLE, PAGE),
    ("activity", "no samples", Status.UNAVAILABLE, PAGE),
]


def _headings() -> set[str]:
    runbook = (django_settings.BASE_DIR / "docs/runbook.md").read_text()
    return {
        re.sub(r"[^a-z0-9 _-]", "", heading.lower()).replace(" ", "-")
        for heading in re.findall(r"^#+ (.+)$", runbook, re.MULTILINE)
    }


def test_every_tab_is_covered() -> None:
    judged = {tab.slug for tab in TABS if tab.judge is not None}
    assert {slug for slug, *_ in STATES} == judged
    # A number of records is neither good nor bad.
    assert {tab.slug for tab in TABS} - judged == {"totals"}


@pytest.mark.parametrize(("slug", "state", "status", "target"), STATES)
def test_each_result_that_is_not_ok_links_to_help(
    monkeypatch: pytest.MonkeyPatch,
    slug: str,
    state: str,
    status: Status,
    target: str,
) -> None:
    user: User = UserFactory.create(is_staff=True, is_superuser=True)
    _set_up(state, monkeypatch)
    [tab] = [tab for tab in TABS if tab.slug == slug]

    found = tab.find(View(user, TimeRange.DAY))

    assert found is not None
    assert found.status is status
    assert found.runbook == target
    assert target in _headings()


@pytest.mark.parametrize("stored", [False, True])
def test_the_warning_about_old_samples_links_to_help(
    client: Client, settings: Any, stored: bool
) -> None:
    settings.OPERATIONS_RUNBOOK_URL = RUNBOOK_URL
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))
    if stored:
        old = timezone.now() - timedelta(minutes=20)
        Sample.objects.create(metric="emails_waiting", at=old, value=1)

    html = client.get(
        reverse("admin:operations_tab", args=["matches"])
    ).content.decode()

    found = re.search(r'<p[^>]*id="operations-warning">(.*?)</p>', html, re.DOTALL)
    assert found
    assert f'href="{RUNBOOK_URL}#{PAGE}"' in found.group(1)
    assert "What to do" in found.group(1)
