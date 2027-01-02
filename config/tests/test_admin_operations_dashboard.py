"""The overview, tabs, and refreshes of the Operations pages (#806, ADR
0165). ``test_admin_operations.py`` tests what the tabs say and the
admin's own rules. Made-up data only."""

import logging
import random
import re
from collections.abc import Iterator
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.devdata.operations import seed_operations
from apps.operations.models import Sample
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS
from apps.operations.tests.match_samples import store_no_matches
from apps.operations.tests.queue_records import store_empty_queues
from apps.ratings.services import recompute_ratings
from config import data_stores, operations
from config.celery import HEARTBEAT_CACHE_KEY

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

SLUGS = tuple(tab.slug for tab in TABS)
PAGES = ("", *SLUGS)
RANGES = tuple(time_range.slug for time_range in TimeRange)
QUEUES = ("default", "ratings", "email", "webhooks")
FRAGMENT = {"HX-Request": "true"}
REFRESH = {**FRAGMENT, "X-Operations-Refresh": "true"}
# Each part that not all staff may see, by its tab and its title.
GUARDED = [
    ("matches", "Open disputes", "matches.view_match"),
    ("matches", "Matches by state", "matches.view_match"),
    ("matches", "How matches ended", "audit.view_auditevent"),
    ("activity", "Moderator Questions", "clubs.view_organizerverificationrequest"),
    (
        "activity",
        "Overdue Moderator Questions",
        "clubs.view_organizerverificationrequest",
    ),
    ("activity", "Re-reviews", "clubs.view_organizerrereview"),
    ("activity", "App reviews", "partners.view_applicationreview"),
    ("activity", "Picture reports", "players.view_picturereport"),
    ("activity", "Audit Events by action", "audit.view_auditevent"),
    ("totals", "New Accounts", "accounts.view_user"),
    ("totals", "Data export builds", "accounts.view_user"),
    ("totals", "Profile pictures", "players.view_player"),
    ("totals", "Rated players", "players.view_player"),
    ("totals", "Organizers", "clubs.view_organizer"),
    ("totals", "Linked apps", "partners.view_partnerapplication"),
    ("totals", "Webhook endpoints", "webhooks.view_webhookendpoint"),
]
SECRET = "made-up host and port"


@pytest.fixture(autouse=True)
def broker(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A made-up broker that lists each call."""
    calls: list[str] = []

    def sizes() -> dict[str, int]:
        calls.append("sizes")
        return dict.fromkeys(QUEUES, 0)

    def workers() -> tuple[tuple[str, ...], ...]:
        calls.append("inspection")
        return (tuple(QUEUES),)

    monkeypatch.setattr(operations, "broker_queue_sizes", sizes)
    monkeypatch.setattr(operations, "_worker_queues", workers)
    monkeypatch.setattr(operations, "valkey_version", lambda: "8.1.4")
    return calls


@pytest.fixture(autouse=True)
def _clean_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def staff() -> "_User":
    account: _User = UserFactory.create(is_staff=True)
    return account


@pytest.fixture
def superuser_client(client: Client) -> Client:
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))
    return client


def _url(tab: str = "", time_range: str = "") -> str:
    path = (
        reverse("admin:operations_tab", args=[tab])
        if tab
        else reverse("admin:operations")
    )
    return f"{path}?range={time_range}" if time_range else path


def _html(client: Client, url: str, headers: dict[str, str] | None = None) -> str:
    response = client.get(url, headers=headers or {})
    assert response.status_code == 200
    return response.content.decode()


def _text(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def _tile(html: str, slug: str) -> str:
    """The text of one tile of the overview."""
    found = re.search(rf'<div class="[^"]*" id="tile-{slug}".*?</div>', html, re.DOTALL)
    assert found, slug
    return _text(found.group())


def _nav(html: str, name: str) -> dict[str, str]:
    """The links of one row of links: its text and its address."""
    found = re.search(rf'<nav class="operations-{name}".*?</nav>', html, re.DOTALL)
    assert found, name
    return {
        text: href
        for href, text in re.findall(r'<a [^>]*href="([^"]+)"[^>]*>([^<]+)<', found[0])
    }


# Who sees what (OD26)


def test_od26_staff_see_no_tab_tile_or_page_they_may_not(
    client: Client, staff: "_User"
) -> None:
    client.force_login(staff)

    overview = _html(client, _url())

    assert list(_nav(overview, "tabs")) == [
        "Overview",
        "Requests",
        "Tasks",
        "Data stores",
        "Release",
        "Delivery",
        "Services",
        "Ratings",
        "Activity",
    ]
    assert "tile-matches" not in overview
    assert _url("matches") not in overview
    for headers in ({}, FRAGMENT, REFRESH):
        assert client.get(_url("matches"), headers=headers).status_code == 403
    # Of Activity they see the system's own events alone.
    shown = _html(client, _url("activity")) + _html(client, _url("activity"), REFRESH)
    assert ">System events<" in shown
    for _, title, _ in GUARDED:
        assert title not in shown


@pytest.mark.parametrize(("slug", "title", "permission"), GUARDED)
def test_od26_one_permission_opens_only_its_own_parts(
    client: Client, staff: "_User", slug: str, title: str, permission: str
) -> None:
    app_label, codename = permission.split(".")
    staff.user_permissions.add(
        Permission.objects.get(content_type__app_label=app_label, codename=codename)
    )
    client.force_login(staff)

    overview = _html(client, _url())

    assert f"tile-{slug}" in overview
    shown = _html(client, _url(slug)) + _html(client, _url(slug), REFRESH)
    assert f">{title}<" in shown
    for _, other, needed in GUARDED:
        if needed != permission:
            assert f">{other}<" not in shown
    # Activity has a part for all staff. Matches has none.
    opens = "matches" in {tab for tab, _, needed in GUARDED if needed == permission}
    assert ("tile-matches" in overview) is opens
    assert client.get(_url("matches")).status_code == (200 if opens else 403)


# Addresses


def test_the_range_is_in_every_address(superuser_client: Client) -> None:
    html = _html(superuser_client, _url("tasks", "7d"))

    assert set(_nav(html, "tabs").values()) == {_url(name, "7d") for name in PAGES}
    # The default range needs no name.
    assert _nav(html, "ranges") == {
        "24 hours": _url("tasks"),
        "7 days": _url("tasks", "7d"),
        "30 days": _url("tasks", "30d"),
        "13 months": _url("tasks", "13m"),
    }
    assert f'data-url="{_url("tasks", "7d")}"' in html
    assert re.search(r'<a [^>]*id="operations-tab-tasks"[^>]*aria-current="page"', html)
    assert re.search(r'<a [^>]*id="operations-range-7d"[^>]*aria-current="true"', html)
    tiles = _html(superuser_client, _url("", "7d"))
    assert f'<a href="{_url("ratings", "7d")}">Ratings</a>' in tiles


def test_a_tab_without_a_chart_has_no_ranges(superuser_client: Client) -> None:
    html = _html(superuser_client, _url("release", "7d"))

    assert "operations-ranges" not in html
    # It keeps the range for the next tab.
    assert _nav(html, "tabs")["Tasks"] == _url("tasks", "7d")


@pytest.mark.parametrize(
    "url",
    [
        "?range=1h",
        "?range=",
        "nothing/",
        "tasks/?range=7D",
        "charts/",
    ],
)
def test_an_unknown_tab_or_range_is_not_found(
    superuser_client: Client, url: str
) -> None:
    assert superuser_client.get(_url() + url).status_code == 404


# A page and its fragment


@pytest.mark.parametrize("name", PAGES)
def test_a_fragment_is_the_panel_of_the_page(
    superuser_client: Client, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    now = timezone.now()
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    # What the sessions of the server do changes from one page to the next.
    sessions = data_stores.PostgresSessions(4, 1, 2, 1, 0, 3, 22)
    monkeypatch.setattr(data_stores, "postgres_sessions", lambda: sessions)
    monkeypatch.setattr(data_stores, "waiting_locks", lambda: 0)
    relations = (data_stores.Relation("made_up", 1000),)
    sizes = data_stores.RelationSizes(tables=relations, indexes=relations)
    monkeypatch.setattr(data_stores, "relation_sizes", lambda: sizes)
    monkeypatch.setattr(data_stores, "database_size", lambda: 5_000_000)

    page = _html(superuser_client, _url(name))
    fragment = _html(superuser_client, _url(name), FRAGMENT)

    title, panel = fragment.strip().split("\n", 1)
    assert re.fullmatch(r"<title>[^<]+</title>", title)
    assert title in page
    assert panel.startswith('<div id="operations-panel" data-operations-panel')
    assert panel in page
    assert "<html" not in fragment


def test_a_page_from_the_browsers_history_is_whole(superuser_client: Client) -> None:
    headers = {**FRAGMENT, "HX-History-Restore-Request": "true"}

    assert "<html" in _html(superuser_client, _url("tasks"), headers)


# What a page reads


def test_only_a_page_load_of_tasks_asks_the_workers(
    superuser_client: Client, broker: list[str]
) -> None:
    for name in PAGES:
        if name != "tasks":
            _html(superuser_client, _url(name))
    assert not broker
    assert "not checked" in _html(superuser_client, _url("tasks"), REFRESH)
    assert broker == ["sizes"]

    loaded = _text(_html(superuser_client, _url("tasks")))
    refreshed = _text(_html(superuser_client, _url("tasks"), REFRESH))

    assert broker.count("inspection") == 1
    for text in (loaded, refreshed):
        assert "default 0 yes" in text


def test_od19_no_page_and_no_refresh_loads_the_snapshot(
    superuser_client: Client,
) -> None:
    """Only the sampling task does. The status of the ratings reads the row of
    the snapshot, but never the column that holds it."""
    recompute_ratings()

    for name in PAGES:
        for time_range in RANGES:
            for headers in ({}, REFRESH):
                with CaptureQueriesContext(connection) as queries:
                    _html(superuser_client, _url(name, time_range), headers)
                sql = [query["sql"] for query in queries]
                if name in ("", "ratings"):
                    assert any("ratings_enginesnapshot" in one for one in sql)
                assert not [
                    one
                    for one in sql
                    if '"ratings_enginesnapshot"."snapshot"' in one
                    or ('FROM "ratings_enginesnapshot"' in one and "*" in one)
                ], (name, time_range)


@pytest.mark.operations_history
def test_a_page_runs_the_same_number_of_queries_with_a_full_history(
    superuser_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On a loaded machine a history may take longer than the 2 seconds of a
    # check. The page then rolls back, which is more queries.
    monkeypatch.setattr("config.operations.OPERATIONS_CHECK_TIMEOUT_MS", 0)

    def counts() -> dict[tuple[str, str], int]:
        found = {}
        for time_range in RANGES:
            for name in PAGES:
                with CaptureQueriesContext(connection) as queries:
                    _html(superuser_client, _url(name, time_range))
                found[time_range, name] = len(queries)
        return found

    empty = counts()
    with connection.cursor() as cursor:
        # The release markers set a limit of their own for the rest of this
        # transaction, and the history may take longer to make.
        cursor.execute("SET LOCAL statement_timeout = 0")
    seed_operations(timezone.now(), random.Random(1))  # noqa: S311 - made-up data

    assert counts() == empty


# A failure stays inside its part


def _down(*args: Any, **options: Any) -> Any:
    raise ConnectionError(SECRET)


def test_with_valkey_down_the_pages_load_and_say_so(
    superuser_client: Client,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    store_empty_queues(timezone.now())
    store_no_matches(timezone.now())
    for name in ("get", "set"):
        monkeypatch.setattr(cache, name, _down)
    for name in ("broker_queue_sizes", "_worker_queues"):
        monkeypatch.setattr(operations, name, _down)

    with caplog.at_level(logging.WARNING):
        pages = {name: _html(superuser_client, _url(name)) for name in PAGES}

    overview = pages[""]
    assert "Problem Valkey cannot be reached." in _tile(overview, "data-stores")
    assert "Unavailable" in _tile(overview, "tasks")
    for slug in ("delivery", "ratings", "matches", "activity"):
        assert "OK" in _tile(overview, slug)
    assert "Valkey Cannot be reached" in _text(pages["data-stores"])
    for html in (*pages.values(), caplog.text):
        assert SECRET not in html


@pytest.mark.parametrize(
    ("target", "slugs"),
    [
        ("apps.operations.delivery_health.email_status", "delivery"),
        ("apps.operations.delivery_health.webhook_status", "delivery"),
        ("apps.operations.tabs.rating_freshness", "ratings"),
        ("config.operations.parse_heartbeat", "tasks"),
        ("apps.operations.services.read_latest", "tasks matches activity"),
    ],
)
def test_one_failing_check_makes_only_its_tiles_unavailable(
    superuser_client: Client,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    target: str,
    slugs: str,
) -> None:
    cache.set(HEARTBEAT_CACHE_KEY, timezone.now())
    store_empty_queues(timezone.now())
    store_no_matches(timezone.now())
    monkeypatch.setattr(target, _down)

    with caplog.at_level(logging.WARNING):
        html = _html(superuser_client, _url())

    for name in SLUGS:
        assert ("Unavailable" in _tile(html, name)) is (name in slugs.split()), name
    assert SECRET not in html
    assert SECRET not in caplog.text
    assert "ConnectionError" in caplog.text


def test_failing_history_leaves_the_tiles(
    superuser_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache.set(HEARTBEAT_CACHE_KEY, timezone.now())
    monkeypatch.setattr("apps.operations.services.read_series", _down)

    html = _html(superuser_client, _url())

    assert "OK" in _tile(html, "tasks")
    chart = html[html.index('id="queue-length"') :]
    assert "unavailable" in chart


# The last sample (OD25)


@pytest.mark.parametrize("name", PAGES)
def test_od25_old_samples_are_a_warning_on_every_tab(
    superuser_client: Client, name: str
) -> None:
    now = timezone.now()
    sample = Sample.objects.create(
        metric="emails_waiting", at=now - timedelta(minutes=5), value=1
    )
    warning = "operations-warning"

    assert warning not in _html(superuser_client, _url(name))
    old = now - timedelta(minutes=20)
    Sample.objects.filter(pk=sample.pk).update(at=old)

    html = _html(superuser_client, _url(name))
    assert warning in html
    assert f"Last sample: {old:%Y-%m-%d %H:%M} UTC" in _text(html)


def test_od25_an_unknown_last_sample_is_unavailable(
    superuser_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("apps.operations.services.last_sample_at", _down)

    html = _html(superuser_client, _url("matches"))

    assert "Last sample: unavailable" in _text(html)


# Links

LINKS = {
    "OPERATIONS_APP_PLATFORM_URL": "https://cloud.example.org/apps/1",
    "OPERATIONS_SENTRY_URL": "https://errors.example.org/issues/?project=1&a=b",
    "OPERATIONS_STATUS_URL": "https://status.example.org/",
    "OPERATIONS_RUNBOOK_URL": "https://code.example.org/runbook.md",
}


def test_the_links_come_from_settings(superuser_client: Client, settings: Any) -> None:
    for name in LINKS:
        setattr(settings, name, "")
    without = _html(superuser_client, _url("tasks"))
    assert "operations-links" not in without
    assert "Runbook" not in without

    for name, value in LINKS.items():
        setattr(settings, name, value)
    html = _html(superuser_client, _url("tasks"))

    for value in LINKS.values():
        href = value.replace("&", "&amp;")
        assert f'<a href="{href}" target="_blank" rel="noopener noreferrer">' in html, (
            value
        )
    # No heartbeat yet is a warning, with its section of the runbook.
    assert (
        f'href="{LINKS["OPERATIONS_RUNBOOK_URL"]}#4-the-staff-operations-page"' in html
    )
