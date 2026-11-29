"""The staff Operations page in the admin (#141). Made-up data only.

``<ADMIN_URL>operations/`` shows staff whether ratings, replays,
moderation, and background work are keeping up. It reads only: it offers
no action, records no Audit Event, and shows no personal data. It opens
under the same rules as every other admin page (#101). A check that fails
shows "unavailable", never its error, and the rest of the page renders.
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
from apps.matches.tests.factories import raw_update
from apps.players.models import GenderDivision, Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingReplayRequest, ReplayReason
from apps.ratings.services import replay_ratings, update_ratings_for_match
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
_REAL_BROKER_QUEUE_SIZES = operations._broker_queue_sizes
_REAL_CONSUMING_QUEUES = operations._consuming_queues


def _page() -> str:
    return reverse("admin:operations")


def _login_page() -> str:
    return reverse("admin:login")


@pytest.fixture(autouse=True)
def broker(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A made-up broker: no test reaches Valkey or waits for a worker."""
    state: dict[str, Any] = {
        "sizes": dict.fromkeys(QUEUES, 0),
        "consuming": frozenset(QUEUES),
    }
    monkeypatch.setattr(operations, "_broker_queue_sizes", lambda: state["sizes"])
    monkeypatch.setattr(operations, "_consuming_queues", lambda: state["consuming"])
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


def _html(client: Client) -> str:
    response = client.get(_page())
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


def test_staff_with_totp_whose_session_passed_mfa_sees_the_page(
    staff_client: Client,
) -> None:
    html = _html(staff_client)

    for heading in ("Ratings", "Replays", "Moderation", "Background work"):
        assert f"<h2>{heading}</h2>" in html


def test_a_real_admin_sign_in_opens_the_page() -> None:
    account, secret = staff_with_totp()
    session = sign_in_to_admin(account, secret)

    assert session.client.get(_page()).status_code == 200


def test_an_anonymous_request_is_sent_to_the_admin_login(client: Client) -> None:
    response = client.get(_page())

    assert response.status_code == 302
    assert response["Location"].startswith(_login_page())


@pytest.mark.parametrize("mfa", [False, True])
def test_a_signed_in_non_staff_account_gets_not_found(
    client: Client, mfa: bool
) -> None:
    client.force_login(UserFactory.create(mfa=mfa))

    assert client.get(_page()).status_code == 404


def test_staff_without_totp_gets_the_set_up_page(client: Client) -> None:
    client.force_login(verified_account(is_staff=True))

    response = client.get(_page())

    assert response.status_code == 302
    assert response["Location"].startswith(_login_page())
    login_page = client.get(_login_page())
    assert login_page.status_code == 403
    assert MFA_REQUIRED_MESSAGE in login_page.content.decode()


def test_a_staff_session_past_the_admin_limit_is_sent_to_login(
    staff_client: Client, settings: Any
) -> None:
    age_mfa_steps(staff_client.session, settings.ADMIN_SESSION_SECONDS + 5)

    response = staff_client.get(_page())

    assert response.status_code == 302
    assert response["Location"].startswith(_login_page())


# It offers no action


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_any_method_but_get_and_head_is_not_allowed(
    staff_client: Client, method: str
) -> None:
    before = AuditEvent.objects.count()

    response = getattr(staff_client, method)(_page())

    assert response.status_code == 405
    assert sorted(response["Allow"].replace(" ", "").split(",")) == ["GET", "HEAD"]
    assert AuditEvent.objects.count() == before


def test_head_is_allowed(staff_client: Client) -> None:
    assert staff_client.head(_page()).status_code == 200


def test_the_page_has_no_form_but_the_logout_form(staff_client: Client) -> None:
    html = _html(staff_client)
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


def test_viewing_records_no_audit_event(staff_client: Client) -> None:
    _html(staff_client)

    assert not AuditEvent.objects.exists()


def test_the_page_has_no_inline_script_or_style(staff_client: Client) -> None:
    html = _html(staff_client)

    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.IGNORECASE)
    assert "style=" not in html


# Empty states


def test_every_section_has_an_empty_state(staff_client: Client) -> None:
    html = _html(staff_client)

    ratings = _section(html, "ratings")
    assert "No ratings yet" in ratings
    assert "Oldest unrated match none" in ratings
    assert "Provisional ratings none" in ratings
    assert "No replays yet" in _section(html, "replays")
    assert "Disputed or held matches 0" in _section(html, "moderation")
    work = _section(html, "work")
    assert "Emails waiting 0" in work
    assert "Last worker heartbeat none yet" in work
    assert "unavailable" not in html


# Ratings


def test_the_latest_rating_change_is_shown(staff_client: Client) -> None:
    player: Player = PlayerFactory.create()
    make_history(player, created_at=datetime(2026, 3, 1, 9, 0, tzinfo=UTC))
    make_history(player, created_at=datetime(2026, 3, 9, 14, 5, tzinfo=UTC))

    ratings = _section(_html(staff_client), "ratings")

    assert "Latest rating change 2026-03-09 14:05 UTC" in ratings


def test_the_oldest_unrated_match_is_the_oldest_counted_match_not_considered(
    staff_client: Client,
) -> None:
    rated = _singles(played_on=date(2026, 3, 1))
    assert update_ratings_for_match(rated.pk).value == "updated"
    waiting = _singles(played_on=date(2026, 3, 2))
    newer = _singles(played_on=date(2026, 3, 3))
    _singles(status=MatchStatus.VOIDED, played_on=date(2026, 3, 4))
    for match, when in (
        (rated, datetime(2026, 3, 1, 8, 0, tzinfo=UTC)),
        (waiting, datetime(2026, 3, 2, 10, 30, tzinfo=UTC)),
        (newer, datetime(2026, 3, 3, 11, 0, tzinfo=UTC)),
    ):
        raw_update(match, created_at=when)

    ratings = _section(_html(staff_client), "ratings")

    assert "Oldest unrated match 2026-03-02 10:30 UTC" in ratings


def test_no_unrated_match_once_a_replay_considered_every_counted_match(
    staff_client: Client,
) -> None:
    _singles(played_on=date(2026, 3, 1))
    _singles(played_on=date(2026, 3, 2))
    RatingReplayRequest.objects.create(
        earliest_date=date(2026, 3, 1), reason=ReplayReason.VOID
    )
    replay_ratings(as_of=date(2026, 3, 31))

    ratings = _section(_html(staff_client), "ratings")

    assert "Oldest unrated match none" in ratings


def test_provisional_ratings_are_counted_per_format(staff_client: Client) -> None:
    for _ in range(2):
        make_state(PlayerFactory.create(), rating_format=RatingFormat.SINGLES)
    make_state(
        PlayerFactory.create(),
        rating_format=RatingFormat.MIXED_DOUBLES,
        calculated_as_of=date(2026, 3, 31),
        live_updates_since_recalculation=1,
    )
    make_state(
        PlayerFactory.create(),
        rating_format=RatingFormat.DOUBLES,
        calculated_as_of=date(2026, 3, 31),
        live_updates_since_recalculation=0,
    )

    ratings = _section(_html(staff_client), "ratings")

    assert "Singles 2" in ratings
    assert "Mixed doubles 1" in ratings
    assert "Doubles" not in ratings.replace("Mixed doubles", "")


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

    replays = _section(_html(staff_client), "replays")

    shown = re.findall(r"1\.0\.(\d+)", replays)
    assert shown == [str(day) for day in range(11, 1, -1)]
    assert "2026-03-12 06:00 UTC" in replays
    assert "11.50 s" in replays
    assert "fedcba9876543210" in replays


def test_a_replay_without_a_duration_shows_not_recorded(
    staff_client: Client,
) -> None:
    make_replay(duration=None)

    assert "not recorded" in _section(_html(staff_client), "replays")


# Moderation


def test_disputed_and_held_matches_are_counted(staff_client: Client) -> None:
    _singles(status=MatchStatus.DISPUTED)
    _singles(status=MatchStatus.DISPUTED)
    _singles()

    moderation = _section(_html(staff_client), "moderation")

    assert "Disputed or held matches 2" in moderation


def test_the_review_link_needs_view_match(client: Client, staff: "_User") -> None:
    changelist = reverse("admin:matches_match_changelist")
    client.force_login(staff)
    assert f'href="{changelist}?held=yes"' not in _html(client)

    staff.user_permissions.add(
        Permission.objects.get(content_type__app_label="matches", codename="view_match")
    )
    client.force_login(staff)

    assert f'href="{changelist}?held=yes"' in _html(client)


# Background work


def test_each_queue_shows_its_waiting_tasks_and_a_worker(
    staff_client: Client, broker: dict[str, Any]
) -> None:
    broker["sizes"] = {"default": 3, "ratings": 0, "email": 7, "webhooks": 0}
    broker["consuming"] = frozenset({"default", "email"})

    work = _section(_html(staff_client), "work")

    assert "default 3 yes" in work
    assert "ratings 0 no worker" in work
    assert "email 7 yes" in work
    assert "webhooks 0 no worker" in work


def test_with_no_worker_every_queue_shows_no_worker(
    staff_client: Client, broker: dict[str, Any]
) -> None:
    broker["consuming"] = frozenset()

    work = _section(_html(staff_client), "work")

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

    work = _section(_html(staff_client), "work")

    assert "Emails waiting 2" in work
    assert "3 hours" in work


# The worker heartbeat (#66)


def test_a_recent_heartbeat_shows_its_time_and_age(staff_client: Client) -> None:
    beat = timezone.now() - timedelta(minutes=3)
    cache.set(HEARTBEAT_CACHE_KEY, beat)

    work = _section(_html(staff_client), "work")

    assert f"Last worker heartbeat {beat:%Y-%m-%d %H:%M} UTC (3" in work
    assert "minutes ago)" in work
    assert "late" not in work


def test_a_heartbeat_older_than_15_minutes_is_late(staff_client: Client) -> None:
    cache.set(HEARTBEAT_CACHE_KEY, timezone.now() - timedelta(minutes=20))

    work = _section(_html(staff_client), "work")

    assert "minutes ago) late" in work


def test_the_heartbeat_task_shows_on_the_page(staff_client: Client) -> None:
    from config.celery import heartbeat

    heartbeat.delay().get()

    report = operations.build_report()
    assert report.heartbeat.ok
    assert report.heartbeat.value is not None
    assert report.heartbeat.value.late is False


def test_a_failing_cache_read_shows_the_heartbeat_unavailable(
    staff_client: Client,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def down() -> object:
        raise ConnectionError("made-up cache host and port")

    monkeypatch.setattr(operations, "_read_heartbeat", down)

    with caplog.at_level(logging.WARNING, logger="config.operations"):
        html = _html(staff_client)

    work = _section(html, "work")
    assert "Last worker heartbeat unavailable" in work
    assert "Emails waiting 0" in work
    assert "made-up cache host" not in html
    assert "made-up cache host" not in caplog.text
    assert "ConnectionError" in caplog.text
    assert "worker_heartbeat" in caplog.text


def test_a_stored_value_that_is_not_a_time_shows_unavailable(
    staff_client: Client,
) -> None:
    cache.set(HEARTBEAT_CACHE_KEY, "made-up text")

    work = _section(_html(staff_client), "work")

    assert "Last worker heartbeat unavailable" in work


# Failures stay inside their check


def test_a_failing_database_check_shows_unavailable_and_the_rest_renders(
    staff_client: Client,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _singles(status=MatchStatus.DISPUTED)

    def broken() -> object:
        raise RuntimeError("made-up secret text from the database")

    monkeypatch.setattr(operations, "_latest_rating_change", broken)

    with caplog.at_level(logging.WARNING, logger="config.operations"):
        html = _html(staff_client)

    assert "Latest rating change unavailable" in _section(html, "ratings")
    assert "Disputed or held matches 1" in _section(html, "moderation")
    assert "made-up secret text" not in html
    assert "made-up secret text" not in caplog.text
    assert "RuntimeError" in caplog.text
    assert "latest_rating_change" in caplog.text


def test_a_failing_query_rolls_back_only_its_own_check(
    staff_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    _singles(status=MatchStatus.DISPUTED)

    def bad_sql() -> object:
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM no_such_table_x7")
        return None

    monkeypatch.setattr(operations, "_latest_rating_change", bad_sql)

    html = _html(staff_client)

    assert "Latest rating change unavailable" in _section(html, "ratings")
    assert "Disputed or held matches 1" in _section(html, "moderation")


def test_each_database_check_runs_under_the_statement_timeout() -> None:
    def show() -> str:
        with connection.cursor() as cursor:
            cursor.execute("SHOW statement_timeout")
            row = cursor.fetchone()
        assert row is not None
        return str(row[0])

    assert operations.OPERATIONS_CHECK_TIMEOUT_MS == 2000
    assert operations._db_check(show)() == "2s"


def test_a_broker_failure_shows_unavailable_and_the_page_loads(
    staff_client: Client,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def down() -> object:
        raise ConnectionRefusedError("made-up broker host and port")

    monkeypatch.setattr(operations, "_broker_queue_sizes", down)
    monkeypatch.setattr(operations, "_consuming_queues", down)

    with caplog.at_level(logging.WARNING, logger="config.operations"):
        html = _html(staff_client)

    work = _section(html, "work")
    for name in QUEUES:
        assert f"{name} unavailable unavailable" in work
    assert "Emails waiting 0" in work
    assert "made-up broker host" not in html
    assert "made-up broker host" not in caplog.text
    assert "ConnectionRefusedError" in caplog.text


# The broker calls themselves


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

    for check in (_REAL_BROKER_QUEUE_SIZES, _REAL_CONSUMING_QUEUES):
        with pytest.raises(Exception):  # noqa: B017, PT011 (any broker error)
            check()

    assert timezone.now() - started < timedelta(seconds=5)


def test_no_worker_reply_means_no_queue_is_consumed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        operations, "_broker_connection", lambda: Connection("memory://")
    )
    monkeypatch.setattr(operations, "INSPECT_TIMEOUT_SECONDS", 0.1)

    assert _REAL_CONSUMING_QUEUES() == frozenset()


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
    replies: object, expected: frozenset[str] | set[str]
) -> None:
    assert operations._queues_from_replies(replies) == frozenset(expected)


# No personal data


def test_the_page_shows_no_personal_data(staff_client: Client) -> None:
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

    html = _html(staff_client)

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
