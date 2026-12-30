"""The tabs of the Operations dashboard (#806): each area's status, and what
each part asks for. Made-up data only."""

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.contrib.auth.models import Permission
from django.core.cache import cache

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.charts.components import Status
from apps.operations import registry
from apps.operations.dashboard import (
    Fact,
    Finding,
    HistoryChart,
    Runbook,
    Section,
    Tab,
    View,
)
from apps.operations.models import Sample
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS
from config import data_stores, operations
from config.celery import HEARTBEAT_CACHE_KEY

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 3, 9, 12, 2, 30, tzinfo=UTC)
SLOT = datetime(2026, 3, 9, 12, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    # The real ones are those of the whole server, other tests included.
    sessions = data_stores.PostgresSessions(4, 1, 2, 1, 0, 3, 22)
    monkeypatch.setattr(data_stores, "postgres_sessions", lambda: sessions)
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def staff() -> User:
    account: User = UserFactory.create(is_staff=True)
    return account


def _tab(slug: str) -> Tab:
    [tab] = [tab for tab in TABS if tab.slug == slug]
    return tab


def _find(slug: str, user: User) -> Finding:
    found = _tab(slug).find(View(user, TimeRange.DAY))
    assert found is not None
    return found


def _grant(user: User, *permissions: str) -> User:
    for permission in permissions:
        app_label, codename = permission.split(".")
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )
    return User.objects.get(pk=user.pk)


# How the tabs are declared


def test_each_tab_has_its_own_short_address() -> None:
    slugs = [tab.slug for tab in TABS]

    assert slugs == [
        "requests",
        "tasks",
        "data-stores",
        "release",
        "delivery",
        "services",
        "security",
        "ratings",
        "matches",
        "activity",
    ]
    # operations/charts/ is the demo page (#805).
    assert "charts" not in slugs
    assert all(re.fullmatch(r"[a-z]+(-[a-z]+)*", slug) for slug in slugs)


def test_each_chart_and_section_has_its_own_element_id() -> None:
    ids = [chart.id for tab in TABS for chart in tab.charts]

    assert len(set(ids)) == len(ids)
    for tab in TABS:
        titles = [fact.title for fact in tab.facts]
        titles += [section.title for section in tab.sections]
        assert len(set(titles)) == len(titles)


def test_od26_every_part_names_a_permission_that_exists() -> None:
    parts: list[Fact | Section | HistoryChart] = []
    for tab in TABS:
        parts += tab.facts
        parts += tab.sections
        parts += tab.charts

    for part in parts:
        if part.seen_by in (registry.ALL_STAFF, registry.SUPERUSERS):
            continue
        app_label, codename = part.seen_by.split(".")
        assert Permission.objects.filter(
            content_type__app_label=app_label, codename=codename
        ).exists(), part.title


def test_each_runbook_link_names_a_heading() -> None:
    runbook = (django_settings.BASE_DIR / "docs/runbook.md").read_text()
    anchors = {
        re.sub(r"[^a-z0-9 _-]", "", heading.lower()).replace(" ", "-")
        for heading in re.findall(r"^#+ (.+)$", runbook, re.MULTILINE)
    }

    assert set(Runbook) <= anchors


# Tasks


def _heartbeat(ago: timedelta) -> None:
    cache.set(HEARTBEAT_CACHE_KEY, NOW - ago)


def _waiting(value: float, label: str = "email", at: datetime = SLOT) -> None:
    Sample.objects.create(metric="queue_length", label=label, at=at, value=value)


def test_tasks_with_a_recent_heartbeat_are_ok(staff: User) -> None:
    _heartbeat(3 * MINUTE)
    _waiting(99)

    found = _find("tasks", staff)

    assert (found.status, found.runbook) == (Status.OK, "")


@pytest.mark.parametrize(
    ("value", "status"),
    [
        (100, Status.WARNING),
        (999, Status.WARNING),
        (1000, Status.PROBLEM),
    ],
)
def test_a_long_queue_is_named(staff: User, value: int, status: Status) -> None:
    _heartbeat(3 * MINUTE)
    _waiting(value)
    _waiting(5, "ratings")

    found = _find("tasks", staff)

    assert found.status is status
    assert "email" in found.reason
    assert "ratings" not in found.reason
    assert found.runbook == Runbook.COMMON_CAUSES


def test_od25_an_old_queue_sample_says_nothing_about_now(staff: User) -> None:
    _heartbeat(3 * MINUTE)
    _waiting(5000, at=SLOT - 20 * MINUTE)

    assert _find("tasks", staff).status is Status.OK


@pytest.mark.parametrize(
    ("ago", "waiting", "status", "reason"),
    [
        (20 * MINUTE, 0, Status.PROBLEM, "heartbeat"),
        # The more serious of two findings is the one shown.
        (20 * MINUTE, 150, Status.PROBLEM, "heartbeat"),
        (None, 0, Status.WARNING, "heartbeat"),
        (None, 150, Status.WARNING, "heartbeat"),
        (None, 5000, Status.PROBLEM, "email"),
    ],
)
def test_a_late_or_missing_heartbeat(
    staff: User, ago: timedelta | None, waiting: int, status: Status, reason: str
) -> None:
    if ago is not None:
        _heartbeat(ago)
    _waiting(waiting)

    found = _find("tasks", staff)

    assert found.status is status
    assert reason in found.reason


def _down(*args: Any) -> Any:
    raise ConnectionError("made-up host and port")


def test_an_unreadable_heartbeat_is_unavailable_and_valkey_is_a_problem(
    staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(operations, "_read_heartbeat", _down)

    assert _find("tasks", staff).status is Status.UNAVAILABLE
    stores = _find("data-stores", staff)
    assert stores.status is Status.PROBLEM
    assert stores.reason == "Valkey cannot be reached."
    # These two read nothing from the cache.
    assert _find("delivery", staff).status is Status.OK
    assert _find("ratings", staff).status is Status.OK


def test_a_heartbeat_that_is_not_a_time_does_not_blame_valkey(staff: User) -> None:
    cache.set(HEARTBEAT_CACHE_KEY, "made-up text")

    assert _find("tasks", staff).status is Status.UNAVAILABLE
    assert _find("data-stores", staff).status is Status.OK


# Delivery and ratings follow the public status


@pytest.mark.parametrize(
    ("late", "status", "word"),
    [
        ((), Status.OK, "on time"),
        (("email",), Status.PROBLEM, "Emails"),
        (("webhook",), Status.PROBLEM, "Webhook events"),
        (("email", "webhook"), Status.PROBLEM, "Emails and webhook events"),
    ],
)
def test_delivery_follows_the_public_status(
    staff: User,
    monkeypatch: pytest.MonkeyPatch,
    late: tuple[str, ...],
    status: Status,
    word: str,
) -> None:
    for name in late:
        monkeypatch.setattr(f"apps.operations.tabs.{name}_status", lambda: "delayed")

    found = _find("delivery", staff)

    assert found.status is status
    assert word in found.reason


def test_late_ratings_say_how_late(staff: User) -> None:
    from apps.ratings.models import RatingReplayRequest, ReplayReason

    request = RatingReplayRequest.objects.create(
        earliest_date=NOW.date(), reason=ReplayReason.VOID
    )
    assert _find("ratings", staff).status is Status.OK
    RatingReplayRequest.objects.filter(pk=request.pk).update(
        created_at=NOW - timedelta(hours=2)
    )

    found = _find("ratings", staff)

    assert found.status is Status.PROBLEM
    assert "2\xa0hours" in found.reason


# Activity: the status is made only of what this person may see (OD26)

QUESTIONS = "clubs.view_organizerverificationrequest"
REREVIEWS = "clubs.view_organizerrereview"
APP_REVIEWS = "partners.view_applicationreview"


@pytest.fixture
def queues(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    counts = {
        "_open_question_count": 4,
        "_overdue_question_count": 1,
        "_open_rereview_count": 20,
        "_open_app_review_count": 300,
    }
    for name in counts:
        monkeypatch.setattr(operations, name, lambda n=name: counts[n])
    return counts


@pytest.mark.parametrize(
    ("permissions", "status", "number"),
    [
        ((REREVIEWS,), Status.OK, "20"),
        ((APP_REVIEWS,), Status.OK, "300"),
        ((REREVIEWS, APP_REVIEWS), Status.OK, "320"),
        # The overdue ones are 1 of the 4 open ones.
        ((QUESTIONS,), Status.WARNING, "1"),
    ],
)
def test_od26_activity_counts_only_what_the_person_may_see(
    staff: User,
    queues: dict[str, Any],
    permissions: tuple[str, ...],
    status: Status,
    number: str,
) -> None:
    found = _find("activity", _grant(staff, *permissions))

    assert found.status is status
    assert re.findall(r"\d+", found.reason) == [number]


def test_od26_a_hidden_count_that_fails_shows_nowhere(
    staff: User, queues: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(operations, "_open_app_review_count", _down)

    assert _find("activity", _grant(staff, REREVIEWS)).status is Status.OK
    both = _grant(staff, REREVIEWS, APP_REVIEWS)
    assert _find("activity", both).status is Status.UNAVAILABLE


def test_matches_give_the_count(staff: User, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operations, "_disputed_or_held_count", lambda: 7)

    found = _find("matches", staff)

    assert found.status is Status.OK
    assert "7" in found.reason
