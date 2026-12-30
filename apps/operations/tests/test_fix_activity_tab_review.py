"""What the review of the Activity tab found (#814): a count of Account
deletions, reports about the viewer, times that did not fit together, and a sum
that counted one request twice. Made-up data only."""

import re
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.db import connection
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.charts.components import Status
from apps.clubs.tests.factories import ClubRoleFactory, OrganizerMemberFactory
from apps.operations import services
from apps.operations.audit_groups import LEFT_OUT
from apps.operations.collectors import read_audit_events
from apps.operations.dashboard import Page, View, build_page
from apps.operations.models import DailySample, ReleaseKind, ReleaseMarker, Sample
from apps.operations.review_queues import QUEUES
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS
from apps.operations.tests.dashboard_privacy import page_url
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.factories import make_replay

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 27, 12, 4, tzinfo=UTC)
TODAY = date(2026, 12, 27)
DAY = timedelta(days=1)
REPORTS = tuple(queue.slug for queue in QUEUES if queue.slug.endswith("_reports"))
TITLES = {queue.slug: queue.title for queue in QUEUES}
# The number that waits in each queue. No sum of some is a number of another.
WAITING = {slug: 1000 + 2**n for n, slug in enumerate(TITLES)}


@pytest.fixture(autouse=True)
def _clean_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)


def _staff(*permissions: str, **fields: Any) -> User:
    account: User = UserFactory.create(is_staff=True, **fields)
    for permission in permissions:
        app_label, codename = permission.split(".")
        account.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )
    return User.objects.get(pk=account.pk)


def _moderator() -> User:
    return _staff(*{queue.seen_by for queue in QUEUES})


def _page(
    user: User, time_range: TimeRange = TimeRange.DAY, now: datetime = NOW
) -> Page:
    return build_page(View(user, time_range, now=now), TABS, "activity")


def _daily(metric: str, value: float, day: date, label: str = "") -> None:
    parts = dict.fromkeys(("minimum", "average", "maximum", "last", "total"), value)
    DailySample.objects.create(metric=metric, label=label, day=day, samples=1, **parts)


def _sample_queues(age: float = 7200, *, leave_out: tuple[str, ...] = ()) -> None:
    at = NOW.replace(minute=0)
    for slug, waiting in WAITING.items():
        _daily(f"{slug}_closed", 77, TODAY)
        _daily(f"{slug}_close_time", age, TODAY)
        if slug not in leave_out:
            Sample.objects.create(metric=f"{slug}_waiting", at=at, value=waiting)
            Sample.objects.create(metric=f"{slug}_oldest_age", at=at, value=age)
    Sample.objects.create(metric="moderator_questions_overdue", at=at, value=0)


def _facts(page: Page) -> dict[str, str]:
    return {row.title: row.value.text for row in page.facts}


def _lines(page: Page) -> set[str]:
    return {line.label for chart in page.charts for line in chart.series}


def _reason(page: Page) -> str:
    assert page.finding is not None
    return page.finding.reason


# 1. Written only when an Account is deleted, so its count is one of deletions


def test_od8_no_count_shows_the_account_deletions_of_a_day() -> None:
    account = _staff()
    day = datetime(2026, 12, 20, tzinfo=UTC)
    AuditEvent.objects.bulk_create(
        [
            AuditEvent(
                created_at=day + timedelta(hours=3),
                action=AuditAction.ORGANIZER_NAME_REMOVE,
                target_content_type=ContentType.objects.get_for_model(User),
                target_object_id=str(account.pk),
            )
        ]
    )

    readings = list(read_audit_events(day))

    assert readings
    assert not [reading for reading in readings if reading.value]
    assert AuditAction.ORGANIZER_NAME_REMOVE in LEFT_OUT


# 2. A report about the viewer. The admin list hides it, so the number may not
# tell of it


def _organizer(user: User) -> None:
    OrganizerMemberFactory.create(account=user)


def _club(user: User) -> None:
    ClubRoleFactory.create(account=user)


def _picture(user: User) -> None:
    player = PlayerFactory.create(account=user)
    Player.objects.filter(pk=player.pk).update(picture_key="a" * 32)


TIES = [
    pytest.param(_organizer, ("organizer_reports",), id="organizer"),
    pytest.param(_club, ("club_reports", "club_picture_reports"), id="club"),
    pytest.param(_picture, ("picture_reports",), id="picture"),
]


@pytest.mark.parametrize("superuser", [False, True])
@pytest.mark.parametrize(("tie", "hidden"), TIES)
def test_a_queue_that_may_hold_a_report_about_the_viewer_is_hidden(
    client: Client,
    tie: Callable[[User], None],
    hidden: tuple[str, ...],
    superuser: bool,
) -> None:
    _sample_queues()
    user = _staff(is_superuser=True) if superuser else _moderator()
    tie(user)

    page = _page(user)

    facts = _facts(page)
    for slug, title in TITLES.items():
        is_hidden = slug in hidden
        assert facts[title].startswith("Not shown, because you ") is is_hidden
        assert (f"{WAITING[slug]:,}" in facts[title]) is not is_hidden
        assert ("77" in facts[title]) is not is_hidden
        assert (title in _lines(page)) is not is_hidden
    client.force_login(user)
    for time_range in TimeRange:
        for slug in ("activity", ""):
            html = client.get(page_url(slug, time_range)).content.decode()
            for one in hidden:
                assert f"{WAITING[one]:,}" not in html
                # Nor in the data of a chart.
                assert not re.search(rf"(?<![\d.]){WAITING[one]}(?!\d)", html)


@pytest.mark.parametrize(("tie", "hidden"), TIES)
def test_the_status_does_not_tell_of_a_hidden_queue(
    tie: Callable[[User], None], hidden: tuple[str, ...]
) -> None:
    _sample_queues()
    user = _moderator()
    before = _reason(_page(user))
    tie(user)
    after = _reason(_page(user))

    def total(reason: str) -> int:
        return int(reason.removeprefix("Waiting for review: ").replace(",", "")[:-1])

    assert total(before) - total(after) == sum(WAITING[slug] for slug in hidden)


@pytest.mark.parametrize(("tie", "hidden"), TIES)
def test_the_status_does_not_say_that_a_hidden_queue_is_unknown(
    tie: Callable[[User], None], hidden: tuple[str, ...]
) -> None:
    _sample_queues(leave_out=hidden)
    user = _moderator()
    tie(user)

    page = _page(user)

    assert page.finding is not None
    assert page.finding.status is Status.OK


def test_when_the_ties_cannot_be_read_every_report_queue_is_hidden(
    client: Client,
) -> None:
    _sample_queues()
    user = _moderator()
    client.force_login(user)
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE clubs_organizermember RENAME TO made_up_gone")

    # The other tabs, whose links the page shows, still open too.
    for slug in ("activity", "", "tasks"):
        response = client.get(page_url(slug))
        assert response.status_code == 200
        for one in REPORTS:
            assert f"{WAITING[one]:,}" not in response.content.decode()
    page = _page(user)
    assert {TITLES[slug] for slug in REPORTS}.isdisjoint(_lines(page))
    assert {TITLES[slug] for slug in TITLES if slug not in REPORTS} == _lines(page)


# 3. The system events are whole days, of every kind


def _events(user: User, time_range: TimeRange, now: datetime = NOW) -> list[str]:
    page = _page(user, time_range, now)
    [section] = [one for one in page.sections if one.title == "System events"]
    assert section.available
    return [f"{e.time_text} {e.text}" for e in section.context["chart"].events]


def test_the_first_day_of_the_system_events_is_whole() -> None:
    first = datetime(2026, 12, 20, tzinfo=UTC)
    before = first - timedelta(minutes=1)
    make_replay(created_at=before, engine_version="1.1.0")
    make_replay(created_at=first, engine_version="1.2.0")
    make_replay(created_at=first + timedelta(hours=13), engine_version="1.2.0")
    for at, value in ((before, "a" * 40), (first, "b" * 40)):
        ReleaseMarker.objects.create(kind=ReleaseKind.WEB, value=value, at=at)
    _daily("audit_actions", 2, first.date(), "match.bulk_void")
    _daily("audit_actions", 5, before.date(), "match.bulk_void")

    assert _events(_staff("audit.view_auditevent"), TimeRange.WEEK) == [
        "2026-12-20 13:00 UTC Replays: 2",
        "2026-12-20 00:00 UTC Release bbbbbbb",
        "2026-12-20 00:00 UTC Engine 1.2.0, before 1.1.0",
        "2026-12-20 Bulk voids: 2",
    ]


def test_no_day_before_the_first_one_shows_after_midnight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At 00:30 the newest counted day is the one before yesterday."""
    now = datetime(2026, 12, 27, 0, 30, tzinfo=UTC)
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    _daily("audit_actions", 2, date(2026, 12, 25), "match.bulk_void")

    assert _events(_staff("audit.view_auditevent"), TimeRange.DAY, now) == []


# 4. The sums of a year begin with the first day that is kept


def test_a_year_leaves_out_the_day_that_the_next_roll_up_deletes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 27, 0, 10, tzinfo=UTC)
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    first = services.shown_days(397, now)[0]
    _daily("audit_actions", 3, first, "match.confirm")
    _daily("audit_actions", 40, first - DAY, "match.confirm")

    totals = services.read_totals(["audit_actions"], TimeRange.YEAR)

    assert totals == {("audit_actions", "match.confirm"): 3}


# 5. A request with an open question waits once


def test_a_request_with_an_open_question_counts_once() -> None:
    _sample_queues()

    total = sum(WAITING.values()) - WAITING["moderator_questions"]
    assert _reason(_page(_moderator())) == f"Waiting for review: {total:,}."


# 7. Nothing takes 0 minutes


def test_a_time_under_a_minute_is_said_in_words() -> None:
    _sample_queues(age=59)

    text = _facts(_page(_moderator()))["App reviews"]

    assert "the oldest for less than a minute" in text
    assert re.search(r"median time to close less than a minute$", text)
