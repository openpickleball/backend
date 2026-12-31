"""The staff Operations pages in the admin (#141, #806). Made-up data only.

``<ADMIN_URL>operations/`` is an overview, and each tab has an address
under it. They show staff whether ratings, replays, and
background work are keeping up. They read only: they offer no action,
record no Audit Event, and show no personal data. They open under the
same rules as every other admin page (#101). A check that fails shows
"unavailable", never its error, and the rest of the page renders.
"""

import logging
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from kombu import Connection, Exchange, Queue
from kombu.pidbox import Mailbox

from apps.accounts.tests.admin import (
    age_mfa_steps,
    sign_in_to_admin,
    staff_with_totp,
    verified_account,
)
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.emails.models import QueuedEmail
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, MatchStatus, RatingFormat, Team
from apps.operations.tabs import TABS
from apps.operations.tests.match_samples import (
    store_no_confirmed_match,
    store_no_matches,
)
from apps.operations.tests.queue_records import store_empty_queues
from apps.operations.tests.total_records import store_empty_totals
from apps.operations.tests.webhook_records import store_no_webhooks
from apps.players.models import GenderDivision, Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_history, make_replay, make_state
from config import operations
from config.admin import MFA_REQUIRED_MESSAGE
from config.celery import HEARTBEAT_CACHE_KEY

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

QUEUES = ("default", "ratings", "email", "webhooks")
MENS_SINGLES = {Team.A: (GenderDivision.MENS,), Team.B: (GenderDivision.MENS,)}
# The real broker calls, kept before the autouse fixture replaces them.
_REAL_BROKER_QUEUE_SIZES = operations.broker_queue_sizes
_REAL_CONSUMING_QUEUES = operations._consuming_queues
_REAL_WORKER_QUEUES = operations._worker_queues
_REAL_VALKEY_VERSION = operations.valkey_version


TAB_PERMISSIONS = {
    "matches": ("matches.view_match",),
    "activity": (
        "clubs.view_organizerverificationrequest",
        "clubs.view_organizerrereview",
        "partners.view_applicationreview",
    ),
    "totals": ("clubs.view_organizer", "clubs.view_club", "players.view_player"),
}
# The overview is the empty name.
PAGES = ("", *(tab.slug for tab in TABS))
OPEN_PAGES = tuple(
    name for name in PAGES if name not in TAB_PERMISSIONS and name != "security"
)
# What the page's script sends for a tab or range, and with its timer.
FRAGMENT = {"HX-Request": "true"}
REFRESH = {**FRAGMENT, "X-Operations-Refresh": "true"}


def _page(tab: str = "") -> str:
    if not tab:
        return reverse("admin:operations")
    return reverse("admin:operations_tab", args=[tab])


def _login_page() -> str:
    return reverse("admin:login")


@pytest.fixture(autouse=True)
def broker(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A made-up broker: no test reaches Valkey or waits for a worker."""
    state: dict[str, Any] = {
        "sizes": dict.fromkeys(QUEUES, 0),
        "consuming": frozenset(QUEUES),
    }
    monkeypatch.setattr(operations, "broker_queue_sizes", lambda: state["sizes"])
    monkeypatch.setattr(
        operations, "_worker_queues", lambda: (tuple(sorted(state["consuming"])),)
    )
    monkeypatch.setattr(operations, "valkey_version", lambda: "8.1.4")
    return state


@pytest.fixture(autouse=True)
def no_heartbeat() -> Iterator[None]:
    """No worker heartbeat in the in-memory cache, before or after."""
    cache.delete(HEARTBEAT_CACHE_KEY)
    yield
    cache.delete(HEARTBEAT_CACHE_KEY)


@pytest.fixture
def staff() -> "_User":
    account: _User = UserFactory.create(is_staff=True)
    return account


@pytest.fixture
def staff_client(client: Client, staff: "_User") -> Client:
    client.force_login(staff)
    return client


@pytest.fixture
def superuser_client(client: Client) -> Client:
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))
    return client


def _grant(account: "_User", *permissions: str) -> None:
    for permission in permissions:
        app_label, codename = permission.split(".")
        account.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )


def _html(client: Client, tab: str = "", **options: Any) -> str:
    response = client.get(_page(tab), **options)
    assert response.status_code == 200
    return response.content.decode()


def _section(html: str, name: str) -> str:
    """The text of the section whose id is ``ops-<name>``."""
    match = re.search(
        rf'<div class="module" id="ops-{name}">(.*?)</div>', html, re.DOTALL
    )
    assert match, name
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", match.group(1)))


def _singles(**kwargs: Any) -> Match:
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        divisions=MENS_SINGLES,
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
        **kwargs,
    )
    return match


# Who may open it (#101's rules, unchanged)


def test_staff_with_totp_whose_session_passed_mfa_sees_every_page(
    superuser_client: Client,
) -> None:
    titles = ("Overview", *(tab.title for tab in TABS))
    for name, title in zip(PAGES, titles, strict=True):
        html = _html(superuser_client, name)

        assert f"<h2>{title}</h2>" in html
        assert f"<title>{title} | Operations" in html


def test_a_real_admin_sign_in_opens_the_page() -> None:
    account, secret = staff_with_totp()
    session = sign_in_to_admin(account, secret)

    assert session.client.get(_page()).status_code == 200


every_page = pytest.mark.parametrize("name", PAGES)
every_way = pytest.mark.parametrize("headers", [{}, FRAGMENT, REFRESH])


def _assert_no_admin_session(response: Any, headers: dict[str, str]) -> None:
    """The login page for a person, and a refusal for a timed refresh."""
    if headers == REFRESH:
        assert response.status_code == 403
        assert "no-store" in response["Cache-Control"]
        return
    assert response.status_code == 302
    assert response["Location"].startswith(_login_page())


@every_page
@every_way
def test_an_anonymous_request_is_sent_to_the_admin_login(
    client: Client, name: str, headers: dict[str, str]
) -> None:
    response = client.get(_page(name), headers=headers)

    _assert_no_admin_session(response, headers)


@every_page
@every_way
@pytest.mark.parametrize("mfa", [False, True])
def test_a_signed_in_non_staff_account_gets_not_found(
    client: Client, name: str, headers: dict[str, str], mfa: bool
) -> None:
    # A permission alone opens nothing.
    client.force_login(UserFactory.create(mfa=mfa, is_superuser=True))

    assert client.get(_page(name), headers=headers).status_code == 404


@every_page
@every_way
def test_staff_without_totp_gets_the_set_up_page(
    client: Client, name: str, headers: dict[str, str]
) -> None:
    client.force_login(verified_account(is_staff=True, is_superuser=True))

    response = client.get(_page(name), headers=headers)

    _assert_no_admin_session(response, headers)
    login_page = client.get(_login_page())
    assert login_page.status_code == 403
    assert MFA_REQUIRED_MESSAGE in login_page.content.decode()


@every_page
@every_way
def test_a_staff_session_past_the_admin_limit_is_sent_to_login(
    superuser_client: Client, settings: Any, name: str, headers: dict[str, str]
) -> None:
    age_mfa_steps(superuser_client.session, settings.ADMIN_SESSION_SECONDS + 5)

    response = superuser_client.get(_page(name), headers=headers)

    _assert_no_admin_session(response, headers)


# It offers no action


@every_page
@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_any_method_but_get_and_head_is_not_allowed(
    superuser_client: Client, method: str, name: str
) -> None:
    before = AuditEvent.objects.count()

    response = getattr(superuser_client, method)(_page(name))

    assert response.status_code == 405
    assert sorted(response["Allow"].replace(" ", "").split(",")) == ["GET", "HEAD"]
    assert AuditEvent.objects.count() == before


@every_page
def test_head_is_allowed(superuser_client: Client, name: str) -> None:
    assert superuser_client.head(_page(name)).status_code == 200


@every_page
@every_way
def test_no_answer_is_stored(
    superuser_client: Client, name: str, headers: dict[str, str]
) -> None:
    response = superuser_client.get(_page(name), headers=headers)

    assert "no-store" in response["Cache-Control"]
    # One address has two answers: the whole page, and its panel.
    assert "HX-Request" in response["Vary"]


@every_page
def test_the_page_has_no_form_but_the_logout_form(
    superuser_client: Client, name: str
) -> None:
    html = _html(superuser_client, name)
    logout = reverse("admin:logout")

    forms = re.findall(r"<form\b[^>]*>.*?</form>", html, re.DOTALL)
    assert len(forms) == 1
    assert f'action="{logout}"' in forms[0]
    rest = html.replace(forms[0], "")
    assert "<form" not in rest
    assert "<input" not in rest
    assert 'type="submit"' not in rest
    assert "<textarea" not in rest
    assert "<select" not in rest


@every_page
def test_viewing_records_no_audit_event(superuser_client: Client, name: str) -> None:
    _html(superuser_client, name)

    assert not AuditEvent.objects.exists()


@every_page
def test_the_page_has_no_inline_script_or_style(
    superuser_client: Client, name: str
) -> None:
    html = _html(superuser_client, name)

    # The charts' numbers are JSON blocks, which run nothing.
    html = re.sub(r'<script id="[a-z-]+" type="application/json">', "", html)
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.IGNORECASE)
    assert "style=" not in html
    assert "<style" not in html


# Empty states


# The day before is shown from 01:10 UTC on, and the day before that until then.
@pytest.mark.parametrize("time", ["00:00", "00:17", "01:15", "12:00"])
def test_every_section_has_an_empty_state(
    superuser_client: Client, monkeypatch: pytest.MonkeyPatch, time: str
) -> None:
    now = datetime.fromisoformat(f"2026-03-10T{time}+00:00")
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    store_empty_queues(now)
    store_empty_totals(now)
    store_no_matches(now)
    store_no_confirmed_match(now)
    store_no_webhooks(now)
    pages = {name: _html(superuser_client, name) for name in PAGES}

    ratings = _section(pages["ratings"], "facts")
    assert "No ratings yet" in ratings
    assert "Unrated matches not known" in ratings
    assert "Engine snapshot none yet" in ratings
    assert "Replay requests waiting 0" in ratings
    assert "Last percentile refresh none known" in ratings
    assert "Provisional ratings none" in ratings
    assert "No replays yet" in _section(pages["ratings"], "replays")
    matches = _section(pages["matches"], "facts")
    assert "Open disputes None" in matches
    assert "Time to confirm Too few" in matches
    assert "Club reports None waiting. None closed" in _section(
        pages["activity"], "facts"
    )
    assert "Nothing in this time range." in pages["activity"]
    totals = _section(pages["totals"], "facts")
    assert "Accounts 0 on" in totals
    assert "Rated players Singles: 0, doubles: 0 on" in totals
    assert "Data exports waiting None" in totals
    builds = _section(pages["totals"], "data-export-builds")
    assert "Runs that ended without an error 0" in builds
    assert "Average time of a run none ended" in builds
    delivery = _section(pages["delivery"], "facts")
    assert "Emails waiting 0" in delivery
    assert "Webhook events waiting None" in delivery
    assert "No hour of this time range is stored yet." in pages["delivery"]
    assert "Last worker heartbeat none yet" in _section(pages["tasks"], "facts")
    for html in pages.values():
        # The gray color of a task that never ran has that name too.
        assert "unavailable" not in html.replace("chart-is-unavailable", "")


# Ratings


def test_the_latest_rating_change_is_shown(staff_client: Client) -> None:
    player: Player = PlayerFactory.create()
    make_history(player, created_at=datetime(2026, 3, 1, 9, 0, tzinfo=UTC))
    make_history(player, created_at=datetime(2026, 3, 9, 14, 5, tzinfo=UTC))

    ratings = _section(_html(staff_client, "ratings"), "facts")

    assert "Latest rating change 2026-03-09 14:05 UTC" in ratings


def test_provisional_ratings_are_counted_in_singles_and_doubles(
    staff_client: Client,
) -> None:
    for _ in range(2):
        make_state(PlayerFactory.create(), rating_format=RatingFormat.SINGLES)
    make_state(
        PlayerFactory.create(),
        rating_format=RatingFormat.DOUBLES,
        calculated_as_of=date(2026, 3, 31),
        live_updates_since_recalculation=1,
    )
    for official in (RatingFormat.SINGLES, RatingFormat.DOUBLES):
        make_state(
            PlayerFactory.create(),
            rating_format=official,
            calculated_as_of=date(2026, 3, 31),
            live_updates_since_recalculation=0,
        )

    ratings = _section(_html(staff_client, "ratings"), "facts")

    assert "Singles 2" in ratings
    assert "Doubles 1" in ratings


# Replays


def test_the_ten_most_recent_replays_are_listed_newest_first(
    staff_client: Client,
) -> None:
    start = datetime(2026, 3, 1, 6, 0, tzinfo=UTC)
    for day in range(12):
        make_replay(
            created_at=start + timedelta(days=day),
            config_version=f"1.0.{day}",
            duration=timedelta(seconds=day + 0.5) if day else None,
        )

    replays = _section(_html(staff_client, "ratings"), "replays")

    shown = re.findall(r"1\.0\.(\d+)", replays)
    assert shown == [str(day) for day in range(11, 1, -1)]
    assert "2026-03-12 06:00 UTC" in replays
    assert "11.50 s" in replays
    assert "fedcba9876543210" in replays


def test_a_replay_without_a_duration_shows_not_recorded(
    staff_client: Client,
) -> None:
    make_replay(duration=None)

    assert "not recorded" in _section(_html(staff_client, "ratings"), "replays")


# Matches (apps/operations/tests/test_matches_tab.py has the rest)


def test_the_review_link_needs_view_match(client: Client, staff: "_User") -> None:
    store_no_matches(timezone.now())
    review = f'href="{reverse("admin:matches_match_changelist")}?held=yes"'
    client.force_login(staff)
    assert client.get(_page("matches")).status_code == 403
    for name in OPEN_PAGES:
        assert review not in _html(client, name)

    _grant(staff, "matches.view_match")
    client.force_login(staff)

    assert review in _html(client, "matches")


# Background work


def test_each_queue_shows_its_waiting_tasks_and_a_worker(
    staff_client: Client, broker: dict[str, Any]
) -> None:
    broker["sizes"] = {"default": 3, "ratings": 0, "email": 7, "webhooks": 0}
    broker["consuming"] = frozenset({"default", "email"})

    work = _section(_html(staff_client, "tasks"), "queues")

    assert "default 3 yes" in work
    assert "ratings 0 no worker" in work
    assert "email 7 yes" in work
    assert "webhooks 0 no worker" in work


def test_with_no_worker_every_queue_shows_no_worker(
    staff_client: Client, broker: dict[str, Any]
) -> None:
    broker["consuming"] = frozenset()

    work = _section(_html(staff_client, "tasks"), "queues")

    for name in QUEUES:
        assert f"{name} 0 no worker" in work


def test_the_email_outbox_count_and_oldest_age_are_shown(
    staff_client: Client,
) -> None:
    for to in ("outbox-a@example.org", "outbox-b@example.org"):
        QueuedEmail.objects.create(
            template="account/email/made_up",
            from_email="noreply@example.org",
            to=to,
            subject="Made-up",
            body="Made-up",
        )
    QueuedEmail.objects.filter(to="outbox-a@example.org").update(
        created_at=timezone.now() - timedelta(hours=3)
    )

    work = _section(_html(staff_client, "delivery"), "facts")

    assert "Emails waiting 2" in work
    assert "3 hours" in work


# The worker heartbeat (#66)


def test_a_recent_heartbeat_shows_its_time_and_age(staff_client: Client) -> None:
    beat = timezone.now() - timedelta(minutes=3)
    cache.set(HEARTBEAT_CACHE_KEY, beat)

    work = _section(_html(staff_client, "tasks"), "facts")

    assert f"Last worker heartbeat {beat:%Y-%m-%d %H:%M} UTC (3" in work
    assert "minutes ago)" in work
    assert "late" not in work


def test_a_heartbeat_older_than_15_minutes_is_late(staff_client: Client) -> None:
    cache.set(HEARTBEAT_CACHE_KEY, timezone.now() - timedelta(minutes=20))

    work = _section(_html(staff_client, "tasks"), "facts")

    assert "minutes ago) late" in work


def test_the_heartbeat_task_shows_on_the_page(staff_client: Client) -> None:
    from config.celery import heartbeat

    heartbeat.delay().get()

    work = _section(_html(staff_client, "tasks"), "facts")
    assert "minutes ago)" in work
    assert "late" not in work


def test_a_failing_cache_read_shows_the_heartbeat_unavailable(
    staff_client: Client,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def down() -> object:
        raise ConnectionError("made-up cache host and port")

    monkeypatch.setattr(operations, "_read_heartbeat", down)

    with caplog.at_level(logging.WARNING, logger="config.operations"):
        html = _html(staff_client, "tasks")

    work = _section(html, "facts")
    assert "Last worker heartbeat unavailable" in work
    assert "default 0 yes" in _section(html, "queues")
    assert "made-up cache host" not in html
    assert "made-up cache host" not in caplog.text
    assert "ConnectionError" in caplog.text
    assert "worker_heartbeat" in caplog.text


def test_a_stored_value_that_is_not_a_time_shows_unavailable(
    staff_client: Client,
) -> None:
    cache.set(HEARTBEAT_CACHE_KEY, "made-up text")

    work = _section(_html(staff_client, "tasks"), "facts")

    assert "Last worker heartbeat unavailable" in work


# Failures stay inside their check


def test_a_failing_database_check_shows_unavailable_and_the_rest_renders(
    superuser_client: Client,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    store_no_matches(timezone.now(), {("open_void_disputes", ""): 1})

    def broken() -> object:
        raise RuntimeError("made-up secret text from the database")

    monkeypatch.setattr(operations, "_latest_rating_change", broken)

    with caplog.at_level(logging.WARNING, logger="config.operations"):
        html = _html(superuser_client, "ratings")

    assert "Latest rating change unavailable" in _section(html, "facts")
    assert "Provisional ratings none" in _section(html, "facts")
    matches = _html(superuser_client, "matches")
    assert "Open void disputes 1, the oldest" in _section(matches, "facts")
    assert "made-up secret text" not in html
    assert "made-up secret text" not in caplog.text
    assert "RuntimeError" in caplog.text
    assert "latest_rating_change" in caplog.text


def test_a_failing_query_rolls_back_only_its_own_check(
    superuser_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_no_matches(timezone.now(), {("open_void_disputes", ""): 1})

    def bad_sql() -> object:
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM no_such_table_x7")
        return None

    monkeypatch.setattr(operations, "_latest_rating_change", bad_sql)

    html = _html(superuser_client, "ratings")

    assert "Latest rating change unavailable" in _section(html, "facts")
    assert "Provisional ratings none" in _section(html, "facts")
    matches = _html(superuser_client, "matches")
    assert "Open void disputes 1, the oldest" in _section(matches, "facts")


def test_each_database_check_runs_under_the_statement_timeout() -> None:
    def show() -> str:
        with connection.cursor() as cursor:
            cursor.execute("SHOW statement_timeout")
            row = cursor.fetchone()
        assert row is not None
        return str(row[0])

    assert operations.OPERATIONS_CHECK_TIMEOUT_MS == 2000
    assert operations.db_check(show)() == "2s"


def test_no_database_check_waits_for_the_compiler_of_postgres() -> None:
    """With 50,000 matches, Postgres took 3 seconds to compile the query of the
    counted matches, and half a second to run it (#813)."""

    def show() -> str:
        with connection.cursor() as cursor:
            cursor.execute("SHOW jit")
            row = cursor.fetchone()
        assert row is not None
        return str(row[0])

    with connection.cursor() as cursor:
        # Its default. The root conftest.py turns it off.
        cursor.execute("SET LOCAL jit = on")
    assert show() == "on"
    assert operations.db_check(show)() == "off"


def test_a_broker_failure_shows_unavailable_and_the_page_loads(
    staff_client: Client,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def down() -> object:
        raise ConnectionRefusedError("made-up broker host and port")

    monkeypatch.setattr(operations, "broker_queue_sizes", down)
    monkeypatch.setattr(operations, "_worker_queues", down)

    with caplog.at_level(logging.WARNING, logger="config.operations"):
        html = _html(staff_client, "tasks")

    work = _section(html, "queues")
    for name in QUEUES:
        assert f"{name} unavailable unavailable" in work
    assert "Last worker heartbeat none yet" in _section(html, "facts")
    assert "made-up broker host" not in html
    assert "made-up broker host" not in caplog.text
    assert "ConnectionRefusedError" in caplog.text


# The broker calls themselves


@pytest.fixture
def _real_workers(broker: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """The real question to the workers, over what the test puts below it."""
    monkeypatch.setattr(operations, "_worker_queues", _REAL_WORKER_QUEUES)


def test_the_broker_connection_is_bounded() -> None:
    with operations._broker_connection() as conn:
        options = conn.transport_options
        assert options is not None
        assert options["socket_timeout"] == 2
        assert options["socket_connect_timeout"] == 2
        assert options["max_retries"] == 0
        assert conn.connect_timeout == 2


def test_queue_sizes_are_read_from_the_broker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = Connection("memory://")
    monkeypatch.setattr(operations, "_broker_connection", lambda: memory)
    with Connection("memory://") as conn:
        channel = conn.channel()
        queue = Queue("email", Exchange("email", type="direct"), routing_key="email")
        queue(channel).declare()
        producer = conn.Producer(channel)
        for _ in range(2):
            producer.publish({"probe": True}, exchange="email", routing_key="email")

        sizes = _REAL_BROKER_QUEUE_SIZES()

        queue(channel).purge()

    assert sizes == {"default": 0, "ratings": 0, "email": 2, "webhooks": 0}


@pytest.mark.usefixtures("_real_workers")
def test_an_unreachable_broker_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    unreachable = Connection(
        "redis://127.0.0.1:1/0",
        connect_timeout=2,
        transport_options={
            "socket_timeout": 2,
            "socket_connect_timeout": 2,
            "max_retries": 0,
        },
    )
    monkeypatch.setattr(operations, "_broker_connection", lambda: unreachable)
    started = timezone.now()

    for check in (
        _REAL_BROKER_QUEUE_SIZES,
        _REAL_CONSUMING_QUEUES,
        _REAL_VALKEY_VERSION,
    ):
        with pytest.raises(Exception):  # noqa: B017, PT011 (any broker error)
            check()

    assert timezone.now() - started < timedelta(seconds=7)


def _answer(info: dict[str, object], monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A made-up Valkey that gives ``info``, and lists what it was asked."""
    asked: list[str] = []

    class Client:
        def info(self, section: str) -> dict[str, object]:
            asked.append(section)
            return info

    class Channel:
        client = Client()

    class Answering:
        default_channel = Channel()

        def ensure_connection(self, max_retries: int) -> None:
            assert max_retries == 0

        def __enter__(self) -> "Answering":
            return self

        def __exit__(self, *args: object) -> None:
            pass

    monkeypatch.setattr(operations, "_broker_connection", Answering)
    return asked


@pytest.mark.parametrize(
    ("info", "version"),
    [
        # Valkey also gives the version of Redis that it is compatible with.
        ({"redis_version": "7.2.4", "valkey_version": "8.1.4"}, "8.1.4"),
        ({"redis_version": "7.2.4"}, "7.2.4"),
        # The client reads a version of two numbers as a number.
        ({"valkey_version": 9.1}, "9.1"),
    ],
)
def test_the_valkey_version_is_read_from_the_server_section(
    monkeypatch: pytest.MonkeyPatch, info: dict[str, object], version: str
) -> None:
    asked = _answer({"executable": "/made/up/path", **info}, monkeypatch)

    assert _REAL_VALKEY_VERSION() == version
    assert asked == ["server"]


@pytest.mark.parametrize("value", [None, "", "unknown", "203.0.113.77", "8.1.4\n"])
def test_od3_a_valkey_version_of_another_shape_is_refused(
    monkeypatch: pytest.MonkeyPatch, value: object
) -> None:
    _answer({"valkey_version": value}, monkeypatch)

    with pytest.raises(ValueError, match="no version") as caught:
        _REAL_VALKEY_VERSION()
    assert not value or str(value) not in str(caught.value)


@pytest.mark.usefixtures("_real_workers")
def test_no_worker_reply_means_no_queue_is_consumed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        operations, "_broker_connection", lambda: Connection("memory://")
    )
    monkeypatch.setattr(operations, "INSPECT_TIMEOUT_SECONDS", 0.1)

    assert _REAL_CONSUMING_QUEUES() == frozenset()


@pytest.mark.usefixtures("_real_workers")
def test_worker_replies_name_the_consumed_queues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    def broadcast(self: Mailbox, command: str, **kwargs: Any) -> object:
        calls.append({"command": command, "connection": self.connection, **kwargs})
        return [
            {"celery@made-up-a": [{"name": "default"}, {"name": "email"}]},
            {"celery@made-up-b": [{"name": "ratings"}]},
        ]

    memory = Connection("memory://")
    monkeypatch.setattr(operations, "_broker_connection", lambda: memory)
    monkeypatch.setattr(Mailbox, "_broadcast", broadcast)

    assert _REAL_CONSUMING_QUEUES() == frozenset({"default", "email", "ratings"})
    [call] = calls
    assert call["command"] == "active_queues"
    assert call["connection"] is memory
    assert call["reply"] is True


@pytest.mark.usefixtures("_real_workers")
@pytest.mark.parametrize(
    ("replies", "expected"),
    [
        (None, frozenset()),
        ([], frozenset()),
        ({"celery@made-up-a": [{"name": "default"}]}, frozenset()),
        (["not a mapping", {"celery@made-up-a": [{"name": "email"}]}], {"email"}),
        ([{"celery@made-up-a": "not a list"}], frozenset()),
        ([{"celery@made-up-a": [{"routing_key": "x"}, {"name": 7}]}], frozenset()),
        ([{"celery@made-up-a": ["webhooks", {"name": "ratings"}]}], {"ratings"}),
    ],
)
def test_queue_names_are_read_from_raw_replies(
    monkeypatch: pytest.MonkeyPatch,
    replies: object,
    expected: frozenset[str] | set[str],
) -> None:
    monkeypatch.setattr(operations, "_worker_replies", lambda: replies)

    assert _REAL_CONSUMING_QUEUES() == frozenset(expected)


def test_the_workers_are_in_the_order_of_their_names_and_lose_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    replies = [
        {"celery@made-up-b": [{"name": "ratings"}]},
        {"celery@made-up-a": [{"name": "email"}, {"name": "default"}]},
        {"celery@made-up-c": []},
    ]
    monkeypatch.setattr(operations, "_worker_replies", lambda: replies)

    assert _REAL_WORKER_QUEUES() == (("default", "email"), ("ratings",), ())


# No personal data


def test_no_page_shows_personal_data(superuser_client: Client) -> None:
    player: Player = PlayerFactory.create(
        first_name="Quillon", last_name="Vexmoor", gender_division=GenderDivision.MENS
    )
    other: Player = PlayerFactory.create(gender_division=GenderDivision.MENS)
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [other]},
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
        status=MatchStatus.DISPUTED,
    )
    counted, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [other]},
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
    )
    make_state(player, rating_format=RatingFormat.SINGLES)
    QueuedEmail.objects.create(
        template="account/email/made_up",
        from_email="noreply@example.org",
        to=player.account.email,
        subject="Made-up",
        body="Made-up",
    )

    html = "".join(_html(superuser_client, name) for name in PAGES)

    for value in (
        player.first_name,
        player.last_name,
        player.display_name,
        player.account.email,
        str(player.public_code),
        str(other.public_code),
        str(match.public_code),
        str(counted.public_code),
    ):
        assert value not in html, value


# The admin index links to it


def test_the_admin_index_links_to_the_operations_page(
    staff_client: Client,
) -> None:
    response = staff_client.get(reverse("admin:index"))

    assert response.status_code == 200
    assert f'href="{_page()}"' in response.content.decode()
