"""The Operations dashboard never holds personal data, and these tests can
fail (#818, ADR 0165).

The first half runs the checks of ``dashboard_privacy.py`` on the real
collectors and pages. It names no tab, metric, or collector: it reads them
from the code, so a new one is covered as it is added. The second half
breaks one rule at a time, and the check must say so. Never loosen a check to
let a panel through. ``docs/operations-dashboard.md`` says what to do when one
fails. Made-up data only.
"""

import hashlib
import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import astuple, replace
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.utils import timezone

from apps.accounts import breached
from apps.accounts.tests.factories import UserFactory
from apps.emails import tasks as email_tasks
from apps.emails.models import QueuedEmail
from apps.operations import delivery_records, match_records, registry
from apps.operations.collectors import TOTALS
from apps.operations.dashboard import Drawn, Fact, HistoryChart, Tab
from apps.operations.registry import ALL_STAFF, SUPERUSERS, Reading, Unit
from apps.operations.review_queues import (
    QUEUES,
    closed_count_and_median,
    overdue_questions,
    waiting_and_oldest,
)
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS
from apps.operations.tests.dashboard_privacy import (
    BIRTH_YEAR,
    FIRST_ROW_ID,
    FRAGMENT,
    IDENTIFYING_FIELDS,
    IP_ADDRESSES,
    MARK,
    OTHER_FIELDS,
    PICTURE_KEY,
    REFRESH,
    check_access,
    check_metrics,
    check_no_other_host,
    check_open_parts,
    check_page,
    check_samples,
    check_written,
    facts_and_sections,
    fake_broker,
    field_is_marked,
    find_personal_data,
    make_marked_records,
    page_url,
    recorded_cache,
    run_collectors,
    run_marked_calls,
    run_marked_deliveries,
    run_marked_refusals,
    run_marked_requests,
    run_marked_tasks,
    start_row_ids_high,
)
from apps.operations.tests.registering import make_metric, register
from apps.operations.tests.reviewed_dashboard import (
    REVIEWED_METRICS,
    REVIEWED_OPEN_PARTS,
    ReviewedMetric,
)
from apps.partners.auth import PartnerAuth
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingReplay
from config import (
    counters,
    delivery_counts,
    operations,
    request_counters,
    task_counters,
)
from config.delivery_counts import EmailEnd, PushEnd
from config.service_calls import Service

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

ROLES = ("superuser", "moderator", "staff", "not staff")


@pytest.fixture(autouse=True)
def _broker(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    fake_broker(monkeypatch)
    caplog.set_level(logging.INFO)


@pytest.fixture
def records() -> None:
    make_marked_records()


@pytest.fixture
def player() -> Player:
    """One marked Player, for the tests that need no more."""
    start_row_ids_high()
    made: Player = PlayerFactory.create(
        account=UserFactory.create(email=f"{MARK}@example.com"), first_name=MARK
    )
    return made


def _person(role: str) -> "_User":
    account: _User = UserFactory.create(
        is_staff=role != "not staff", is_superuser=role == "superuser", mfa=True
    )
    if role == "moderator":
        account.groups.add(Group.objects.get(name="Moderator"))
    return account


@pytest.fixture
def collect(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> Callable[[], list[str]]:
    """Run every collector, and check all that they leave behind."""

    def run() -> list[str]:
        caplog.clear()
        with recorded_cache(monkeypatch) as cached:
            run_collectors()
        return [*check_written(cached, caplog.records), *check_samples()]

    return run


# The real dashboard


def _assert_none(problems: Iterable[str]) -> None:
    """Fail with every problem in full, one on each line."""
    listed = list(dict.fromkeys(problems))
    assert not listed, "\n".join(["", *listed])


def test_the_made_up_records_mark_each_identifying_field(records: None) -> None:
    """Without this, an empty record would make every other test pass."""
    fields = (*IDENTIFYING_FIELDS, *OTHER_FIELDS)

    _assert_none(field for field in fields if not field_is_marked(field))
    now = timezone.now()
    day = registry.floor(now, timedelta(days=1)) - timedelta(days=2)
    of_the_day = (day, day + timedelta(days=1))
    assert match_records.matches_by_state().keys() >= {"confirmed", "disputed"}
    assert match_records.counted_by_kind()
    assert match_records.held().count
    assert match_records.oldest_dispute()
    assert match_records.void_disputes().count
    assert all(match_records.open_bulk_voids(now).values())
    assert match_records.bulk_voids_finished(*of_the_day)
    assert match_records.confirm_times(*of_the_day)
    assert match_records.unusual_flags(*of_the_day)
    files = match_records.results_files(*of_the_day)
    assert files.times
    assert files.errors == {"other": 1}
    assert files.rows["recorded"] == 2
    hour = registry.floor(now, timedelta(hours=1))
    of_the_hour = (hour - timedelta(hours=1), hour)
    tries = delivery_records.webhook_tries(*of_the_hour)
    assert tries.results["server_error"] == tries.times["to_800ms"] == 3
    assert tries.retries == 3
    assert delivery_records.lost_events(*of_the_hour)["failed"] == 3
    assert delivery_records.waiting_events()
    assert all(astuple(delivery_records.endpoints(now)))
    assert overdue_questions(now) > 0
    for queue in QUEUES:
        waiting, _ = waiting_and_oldest(queue, now)
        closed, median = closed_count_and_median(queue, now)
        assert waiting, queue.slug
        assert closed, queue.slug
        assert median, queue.slug
    unrated = operations.unrated_matches()
    assert unrated.count
    assert unrated.oldest is not None
    assert unrated.snapshot_bytes > 0
    assert RatingReplay.objects.get().reasons
    assert len(operations._provisional_ratings()) == 2
    assert operations._recent_replays()
    for metric in TOTALS:
        [one] = [one for one in registry.collectors() if metric in one.metrics]
        readings = [r for r in one.read(now) if r.metric == metric.name]
        assert sum(reading.value for reading in readings), metric.name


def test_od3_no_collector_stores_caches_or_logs_personal_data(
    records: None, collect: Callable[[], list[str]]
) -> None:
    _assert_none(collect())


def test_od2_every_metric_and_label_is_reviewed() -> None:
    _assert_none(check_metrics(REVIEWED_METRICS))


def test_od26_every_part_for_all_staff_is_reviewed() -> None:
    _assert_none(check_open_parts(TABS, REVIEWED_OPEN_PARTS))


def test_od3_no_page_shows_caches_or_logs_personal_data(
    records: None,
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Each page and range, as each role that may open it. Nothing on them
    comes from another host."""
    run_collectors()
    problems: list[str] = []
    for role in ROLES[:-1]:
        client.force_login(_person(role))
        caplog.clear()
        with recorded_cache(monkeypatch) as cached:
            for slug in ("", *(tab.slug for tab in TABS)):
                for time_range in TimeRange:
                    for headers in ({}, FRAGMENT, REFRESH):
                        if headers and role != "superuser":
                            continue
                        response = client.get(
                            page_url(slug, time_range), headers=headers
                        )
                        if response.status_code == 403 and role != "superuser":
                            # test_od26_... checks who gets this.
                            continue
                        assert response.status_code == 200
                        html = response.content.decode()
                        problems += [
                            f"{slug or 'overview'}: {problem}"
                            for problem in (
                                *check_page(html),
                                *check_no_other_host(html, response.headers),
                            )
                        ]
        problems += check_written(cached, caplog.records)

    _assert_none(problems)


@pytest.mark.parametrize("role", ROLES)
def test_od26_each_role_sees_only_its_tabs_and_parts(client: Client, role: str) -> None:
    account = _person(role)
    client.force_login(account)

    _assert_none(check_access(client, account, TABS))


# The task counters (#807)


def _counted(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> list[str]:
    caplog.clear()
    with recorded_cache(monkeypatch) as cached:
        run_marked_tasks(timezone.now())
    assert any("failed:" in text for text in cached)
    assert any("unfinished:" in text for text in cached)
    return check_written(cached, caplog.records)


def test_od3_the_task_counters_hold_no_personal_data(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _assert_none(_counted(monkeypatch, caplog))


def test_a_counter_that_holds_the_error_of_a_task_is_found(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def leak(task: Any, state: str | None) -> None:
        counters.write([("HINCRBY", "made-up", f"failed:{task.request.args}", 1)])

    monkeypatch.setattr(task_counters, "run_ended", leak)

    assert any(
        problem.startswith("the cache holds marked text")
        for problem in _counted(monkeypatch, caplog)
    )


# The counters of the outside services (#820)


def _called(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> tuple[str, list[str]]:
    """What the calls wrote, and what is wrong with it."""
    caplog.clear()
    with recorded_cache(monkeypatch) as cached:
        run_marked_calls(timezone.now())
    return "\n".join(cached), check_written(cached, caplog.records)


def test_od3_the_service_counters_hold_no_personal_data(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    written, problems = _called(monkeypatch, caplog)

    _assert_none(problems)
    for service in Service:
        # Both calls were counted, so both were tested.
        assert re.search(rf"^HSET \S+ {service}:failures 0$", written, re.MULTILINE)
        assert re.search(rf"^HINCRBY \S+ {service}:failures 1$", written, re.MULTILINE)
    digest = hashlib.sha1(MARK.encode(), usedforsecurity=False).hexdigest()
    for secret in (digest[:5], PICTURE_KEY, "fcm", "googleapis"):
        assert secret.lower() not in written.lower()


def test_od32_the_password_check_leaves_only_its_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Every command of a password check, whatever it holds: only its calls are
    # looked at.
    commands: list[tuple[Any, ...]] = []
    real_write = counters.write

    def write(sent: Any, **options: Any) -> None:
        if any("password" in str(part) for command in sent for part in command):
            commands.extend(sent)
        real_write(sent, **options)

    monkeypatch.setattr(counters, "write", write)
    now = timezone.now()

    run_marked_calls(now)

    day = int(now.timestamp()) // 86400 * 86400
    state = "open-counters:password-check-state"
    expires = ("EXPIREAT", state, day + 30 * 86400)
    assert commands == [
        ("HSET", state, "passwords:last", day),
        ("HSET", state, "passwords:failures", 0),
        expires,
        ("HSET", state, "passwords:last", day),
        ("HINCRBY", state, "passwords:failures", 1),
        expires,
    ]


def test_a_service_counter_that_holds_an_error_is_found(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def leak(error: Exception) -> Any:
        counters.write([("HINCRBY", "made-up", str(error), 1)])

    monkeypatch.setattr(breached, "_result", leak)

    _, problems = _called(monkeypatch, caplog)

    assert any(p.startswith("the cache holds marked text") for p in problems)


# The counters of what became of emails and pushes (#811)


def _delivered(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> tuple[str, list[str]]:
    caplog.clear()
    with recorded_cache(monkeypatch) as cached:
        run_marked_deliveries(timezone.now())
    return "\n".join(cached), check_written(cached, caplog.records)


def test_od3_the_delivery_counters_hold_no_personal_data(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    written, problems = _delivered(monkeypatch, caplog)

    _assert_none(problems)
    # Every end was counted, so every one was tested.
    for field in (
        *(f"email:{end}" for end in EmailEnd),
        *(f"push:{end}" for end in PushEnd),
        *(f"account:{end}" for end in EmailEnd),
    ):
        assert re.search(rf"^HINCRBY \S+ {field} 1$", written, re.MULTILINE), field
    for word in ("fcm", "googleapis", "example.com"):
        assert word not in written


@pytest.mark.parametrize("what", ["template", "to"])
def test_a_delivery_counter_that_holds_what_was_sent_is_found(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, what: str
) -> None:
    def leak(template: str) -> str:
        return str(QueuedEmail.objects.values_list(what, flat=True)[0])

    def count(end: EmailEnd, group: str, **options: Any) -> None:
        counters.write([("HINCRBY", "made-up", f"{group}:{end}", 1)])

    # A row that is still there when a sent one is gone.
    QueuedEmail.objects.create(template=f"x/email/{MARK}", to=f"{MARK}@example.com")
    monkeypatch.setattr(email_tasks, "group_of", leak)
    monkeypatch.setattr(delivery_counts, "count_email", count)

    _, problems = _delivered(monkeypatch, caplog)

    assert any(p.startswith("the cache holds marked text") for p in problems)


# The counters of what OPEN refused (#816)


def _refused(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> tuple[list[str], list[str]]:
    """What the refusals wrote, and what is wrong with it."""
    caplog.clear()
    with recorded_cache(monkeypatch) as cached:
        run_marked_refusals(timezone.now())
    return cached, check_written(cached, caplog.records)


def test_od3_the_refusal_counters_hold_no_personal_data(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    written, problems = _refused(monkeypatch, caplog)

    _assert_none(problems)
    # Every kind was counted, so each was tested. Nothing but the hour, a name
    # from the code, and a count is in any command.
    hour = int(timezone.now().timestamp()) // 3600 * 3600
    fields = set()
    for command in written:
        name, key, *rest = command.split(" ")
        assert key.startswith("open-counters:security:")
        start = int(key.rsplit(":", 1)[1])
        assert start % 3600 == 0
        assert hour - 3600 <= start <= hour
        if name == "EXPIREAT":
            # The same whenever the write was.
            assert rest == [str(start + 7 * 3600)]
        else:
            assert (name, rest[1:]) == ("HINCRBY", ["1"])
            fields.add(rest[0])
    assert fields == {
        "ticks",
        "failed_sign_ins",
        "failed_second_factors",
        "rate_limited:oauth",
        "partner_tokens:invalid_client",
        "partner_tokens:invalid_token",
        "rate_limited:token_exchange_client",
        "exchange_callers",
        "api_tokens",
        "outbound:scheme",
        "admin_visits:not_staff",
    }


def test_a_refusal_counter_that_holds_the_reason_as_given_is_found(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def leak(request: Any, reason: str) -> None:
        token = request.headers["authorization"]
        counters.write([("HINCRBY", "made-up", token, 1)])

    monkeypatch.setattr(PartnerAuth, "_refuse", staticmethod(leak))

    _, problems = _refused(monkeypatch, caplog)

    assert any(p.startswith("the cache holds marked text") for p in problems)


# The counters of the requests (#808)


def _requested(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> tuple[str, list[str]]:
    """What the requests left in the counters, and what is wrong with it."""
    caplog.clear()
    with recorded_cache(monkeypatch) as cached:
        run_marked_requests(timezone.now())
    return "\n".join(cached), check_written(cached, caplog.records)


def test_od3_the_request_counters_hold_no_personal_data(
    player: Player, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    written, problems = _requested(monkeypatch, caplog)

    _assert_none(problems)
    # Each of these came from a request, so each was tested.
    for name in (
        *("result:app:2xx", "result:sign_in:5xx", "result:other:4xx"),
        *("errors:get_player", "errors:other", "slow:other", "limited:public"),
        *("partner:validation_error", "partner_field:tie", "partner_field:other"),
    ):
        assert re.search(rf"^HINCRBY \S+ {name} \d+$", written, re.MULTILINE), name


@pytest.mark.parametrize("what", ["path", "code"])
def test_a_request_counter_that_holds_what_was_sent_is_found(
    player: Player,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    what: str,
) -> None:
    if what == "path":
        monkeypatch.setattr(
            request_counters, "_names", lambda request, *args: [request.path]
        )
    else:
        monkeypatch.setattr(request_counters, "_known", lambda code, codes: str(code))

    _, problems = _requested(monkeypatch, caplog)

    assert any(p.startswith("the cache holds marked text") for p in problems)


# A collector that breaks a rule


def _collector(
    read: Callable[[], float] = lambda: 1.0, label: str = "", name: str = "made_up"
) -> None:
    metric = make_metric(name, labels=(label,))
    register(metric, read=lambda now: [Reading(name, read(), label)])


@pytest.mark.usefixtures("empty_registry")
def test_a_collector_that_stores_an_open_code_is_found(
    player: Player, collect: Callable[[], list[str]]
) -> None:
    code = str(player.public_code)
    _collector(label=code)

    assert f"a sample of made_up holds an OPEN Code: {code}" in collect()


@pytest.mark.usefixtures("empty_registry")
def test_a_collector_that_stores_an_email_address_is_found(
    player: Player,
    collect: Callable[[], list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert player.account is not None
    email = player.account.email
    with pytest.raises(ValueError, match="bad label"):
        _collector(label=email)
    # Also without the two rules that refuse it first.
    monkeypatch.setattr(registry, "LABEL_PATTERN", r"^.*$")
    with connection.cursor() as cursor:
        for table in ("sample", "dailysample"):
            cursor.execute(
                f"ALTER TABLE operations_{table}"
                f" DROP CONSTRAINT operations_{table}_label_shape"
            )
    _collector(label=email)

    assert f"a sample of made_up holds an email address: {email}" in collect()


@pytest.mark.usefixtures("empty_registry")
def test_a_collector_that_stores_a_row_id_is_found(
    player: Player, collect: Callable[[], list[str]]
) -> None:
    _collector(lambda: float(player.pk))

    assert f"a sample of made_up holds a row id: {player.pk}" in collect()


@pytest.mark.usefixtures("empty_registry")
def test_a_collector_that_logs_an_email_address_is_found(
    player: Player, collect: Callable[[], list[str]]
) -> None:
    assert player.account is not None
    email = player.account.email

    def read() -> float:
        logging.getLogger("apps.operations").info("Read %s", email)
        return 1.0

    _collector(read)

    assert f"the log holds an email address: {email}" in collect()


@pytest.mark.usefixtures("empty_registry")
@pytest.mark.parametrize("whole", [False, True])
def test_a_collector_that_caches_a_player_is_found(
    player: Player, collect: Callable[[], list[str]], whole: bool
) -> None:
    def read() -> float:
        cache.set("made-up", player if whole else player.first_name)
        return 1.0

    _collector(read)
    problems = collect()

    assert any(p.startswith("the cache holds marked text") for p in problems)
    assert whole == any(p.startswith("the cache holds a row id") for p in problems)


@pytest.mark.usefixtures("empty_registry")
def test_a_personal_cache_key_is_found(
    player: Player, collect: Callable[[], list[str]]
) -> None:
    def read() -> float:
        cache.add(f"made-up.{player.pk}", 1)
        return 1.0

    _collector(read)

    problems = collect()
    assert any(p.startswith("the cache holds a row id") for p in problems)


@pytest.mark.usefixtures("empty_registry")
@pytest.mark.parametrize("address", IP_ADDRESSES)
def test_an_ip_address_beside_a_colon_is_found(
    collect: Callable[[], list[str]], address: str
) -> None:
    """A cache key and a log line often put one there."""

    def read() -> float:
        cache.add(f"login:{address}", 1)
        logging.getLogger("apps.operations").info("%s: refused", address)
        return 1.0

    _collector(read)

    assert collect() == [
        f"the cache holds an IP address: {address}",
        f"the log holds an IP address: {address}",
    ]


@pytest.mark.usefixtures("empty_registry")
def test_a_collector_that_fails_was_not_tested(
    collect: Callable[[], list[str]],
) -> None:
    def read() -> float:
        raise RuntimeError

    _collector(read)

    assert collect() == [
        "not tested: Operations collector for made_up failed: RuntimeError",
        "not tested: made_up stored nothing",
    ]


@pytest.mark.usefixtures("empty_registry")
@pytest.mark.parametrize(
    ("entry", "problem"),
    [
        ({}, "made_up is not reviewed"),
        ({"labels": ("a",)}, "made_up has other labels than reviewed"),
        ({"seen_by": SUPERUSERS}, "made_up is seen by others than reviewed"),
        ({"why": " "}, "made_up has no reason"),
    ],
)
def test_a_metric_that_differs_from_its_review_is_found(
    entry: dict[str, Any], problem: str
) -> None:
    register(make_metric(labels=("a", "b")))
    right = ReviewedMetric(seen_by=ALL_STAFF, why="Made up.", labels=("b", "a"))

    assert check_metrics({"made_up": right}) == []
    assert check_metrics({"made_up": replace(right, **entry)} if entry else {}) == [
        problem
    ]


@pytest.mark.usefixtures("empty_registry")
def test_a_review_of_a_metric_that_is_gone_is_found() -> None:
    gone = ReviewedMetric(seen_by=ALL_STAFF, why="Made up.")

    assert check_metrics({"gone": gone}) == ["gone is reviewed but does not exist"]


# A tab that breaks a rule


def _tab(text: str = "1", seen_by: str = ALL_STAFF) -> Tab:
    return Tab("made-up", "Made up", facts=(Fact("Made up", seen_by, lambda _: text),))


def _use_tabs(monkeypatch: pytest.MonkeyPatch, *tabs: Tab) -> None:
    # The view imports the list again for each request.
    monkeypatch.setattr("apps.operations.tabs.TABS", tabs)


@pytest.mark.parametrize(
    ("show", "kind"),
    [
        (lambda player: player.display_name, "marked text"),
        (lambda player: player.account.email, "an email address"),
        (lambda player: str(player.public_code), "an OPEN Code"),
        (lambda player: str(player.public_code).lower().replace("-", "_"), "an OPEN"),
        (lambda player: IP_ADDRESSES[0], "an IP address"),
        (lambda player: IP_ADDRESSES[1], "an IP address"),
        (lambda player: f"{player.pk:,}", "a row id"),
        (lambda player: f"Born in {BIRTH_YEAR}", "a birth year"),
        (lambda player: "Men's doubles 3", "a gender division"),
        (lambda player: "doubles_women 3", "a gender division"),
        (
            lambda player: hashlib.sha256(player.account.email.encode()).hexdigest(),
            "a hash",
        ),
    ],
    ids=(
        *("name", "email", "code", "code with other separators"),
        *("IPv4", "IPv6", "row id", "birth year"),
        *("division", "division in a value", "hash of an email"),
    ),
)
def test_a_page_that_shows_personal_data_is_found(
    player: Player,
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
    show: Callable[[Player], str],
    kind: str,
) -> None:
    _use_tabs(monkeypatch, _tab(show(player)))
    client.force_login(_person("staff"))

    html = client.get(page_url("made-up")).content.decode()

    assert any(problem.startswith(kind) for problem in check_page(html))


def test_a_new_tab_without_a_permission_is_found() -> None:
    assert check_open_parts((_tab(),), {}) == [
        "made-up: 'Made up' is open to all staff and not reviewed"
    ]
    assert check_open_parts((_tab(seen_by=SUPERUSERS),), {}) == []


def test_a_guarded_part_that_is_opened_is_found() -> None:
    """Each real tab, with every part opened to all staff."""
    for tab in TABS:
        parts = facts_and_sections(tab)
        reviewed = {
            (tab.slug, part.title): "Made up."
            for part in parts
            if part.seen_by == ALL_STAFF
        } | {key: why for key, why in REVIEWED_OPEN_PARTS.items() if key[0] == tab.slug}
        guarded = sorted(p.title for p in parts if p.seen_by != ALL_STAFF)
        opened = replace(
            tab,
            facts=tuple(replace(part, seen_by=ALL_STAFF) for part in tab.facts),
            sections=tuple(replace(part, seen_by=ALL_STAFF) for part in tab.sections),
        )

        assert check_open_parts((opened,), reviewed) == [
            f"{tab.slug}: {title!r} is open to all staff and not reviewed"
            for title in guarded
        ]


def test_a_chart_that_opens_a_guarded_metric_is_found() -> None:
    def tab(seen_by: str, metric: str, other: str) -> Tab:
        drawn = Drawn(Unit.COUNT, lambda found: [], seen_by=seen_by)
        return Tab(
            "made-up",
            "Made up",
            charts=(
                HistoryChart(
                    "a", "A", metric, "A", drawn=drawn, also=((other, "Other"),)
                ),
            ),
        )

    # Also when the guarded metric is not the first one.
    for metric, other in (("sign_in_times", "web_busy"), ("web_busy", "sign_in_times")):
        assert check_open_parts((tab("", metric, other),), {}) == []
        assert check_open_parts((tab(ALL_STAFF, metric, other),), {}) == [
            "made-up: 'A' is open to all staff and not reviewed"
        ]


def test_a_chart_that_guards_an_open_metric_needs_no_review() -> None:
    drawn = Drawn(Unit.COUNT, lambda found: [], seen_by="players.view_player")
    chart = HistoryChart("a", "A", "web_busy", "A", drawn=drawn)

    assert check_open_parts((Tab("made-up", "Made up", charts=(chart,)),), {}) == []


def test_an_old_or_empty_review_of_a_part_is_found() -> None:
    assert check_open_parts((), {("a", "Gone"): "Made up."}) == [
        "a: 'Gone' is reviewed but not open to all staff"
    ]
    assert check_open_parts((_tab(),), {("made-up", "Made up"): ""}) == [
        "made-up: 'Made up' has no reason"
    ]


def test_a_server_that_skips_the_permission_check_is_found(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tab with one guarded part, and one with an open part too."""
    guarded = _tab(seen_by="matches.view_match")
    mixed = replace(
        _tab(),
        slug="mixed",
        facts=(*_tab().facts, Fact("Guarded", SUPERUSERS, lambda view: "1")),
    )
    tabs = (guarded, mixed)
    _use_tabs(monkeypatch, *tabs)
    account = _person("staff")
    client.force_login(account)
    assert check_access(client, account, tabs) == []

    monkeypatch.setattr("apps.operations.dashboard.may_see", lambda user, who: True)

    assert check_access(client, account, tabs) == [
        "made-up answers 200, not 403",
        'the overview shows id="tile-made-up"',
        'the overview shows id="operations-tab-made-up"',
        'mixed shows <th scope="row">Guarded</th>',
    ]


def test_a_title_that_the_page_escapes_is_checked(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    title = "Today's matches & more"
    guarded = Fact(title, SUPERUSERS, lambda view: "1")
    tabs = (replace(_tab(), facts=(*_tab().facts, guarded)),)
    _use_tabs(monkeypatch, *tabs)
    for role in ("superuser", "staff"):
        account = _person(role)
        client.force_login(account)
        assert check_access(client, account, tabs) == []

    monkeypatch.setattr("apps.operations.dashboard.may_see", lambda user, who: True)

    [problem] = check_access(client, account, tabs)
    assert problem.startswith("made-up shows ")
    assert "matches &amp; more" in problem


@pytest.mark.usefixtures("empty_registry")
def test_a_guarded_chart_on_the_overview_is_found(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    register(make_metric(seen_by=SUPERUSERS))
    chart = HistoryChart("made-up-chart", "Made up", "made_up", "Y", on_overview=True)
    tabs = (replace(_tab(), charts=(chart,)),)
    _use_tabs(monkeypatch, *tabs)
    for role in ("superuser", "staff"):
        account = _person(role)
        client.force_login(account)
        assert check_access(client, account, tabs) == []

    monkeypatch.setattr("apps.operations.dashboard.may_see", lambda user, who: True)

    assert sorted(check_access(client, account, tabs)) == [
        'made-up shows id="made-up-chart"',
        'the overview shows id="made-up-chart"',
    ]


def test_a_page_open_to_an_account_that_is_not_staff_is_found(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    tabs = (_tab(),)
    _use_tabs(monkeypatch, *tabs)
    account = _person("not staff")
    client.force_login(account)
    assert check_access(client, account, tabs) == []

    monkeypatch.setattr("config.admin._is_active_staff", lambda account: True)

    problems = check_access(client, account, tabs)

    assert "the overview answers 200, not 404" in problems
    assert "made-up answers 200, not 404" in problems


# Another host


@pytest.mark.parametrize(
    "html",
    [
        '<script src="https://cdn.example.com/a.js"></script>',
        '<img src="//cdn.example.com/a.png">',
        '<img srcset="/a.png 1x, https://cdn.example.com/b.png 2x">',
        '<link rel="preload" href="https://cdn.example.com/a.css">',
        '<div hx-get="https://api.example.com/"></div>',
        '<form action="https://api.example.com/"></form>',
        '<p style="background: url(https://cdn.example.com/a.png)"></p>',
        '<style>@import "https://cdn.example.com/a.css";</style>',
        '<style>@import url("https://cdn.example.com/a.css");</style>',
        "<p style=\"background: image-set('//cdn.example.com/a.png' 1x)\"></p>",
        '<meta http-equiv="refresh" content="1; url=https://example.com/">',
        '<meta http-equiv="Refresh" content="1; URL=https://example.com/">',
        '<meta http-equiv="refresh" content="1;URL = \'https://example.com/\'">',
    ],
)
def test_a_page_that_loads_from_another_host_is_found(html: str) -> None:
    [problem] = check_no_other_host(
        html, {"Content-Security-Policy": "default-src 'self'"}
    )

    assert problem.startswith("the page loads ")


LINKED = '<link rel="stylesheet" href="/static/made-up.css">'
POLICY = {"Content-Security-Policy": "default-src 'self'"}


@pytest.fixture
def stylesheet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The file behind ``LINKED``."""
    path = tmp_path / "made-up.css"
    monkeypatch.setattr(
        "django.contrib.staticfiles.finders.find", lambda name: str(path)
    )
    return path


@pytest.mark.parametrize(
    "css",
    [
        "p { background: url(https://cdn.example.com/a.png) }",
        '@import "https://cdn.example.com/a.css";',
        '@import url("https://cdn.example.com/a.css");',
        "@import url(https://cdn.example.com/a.css);",
        '@import"https://cdn.example.com/a.css";',
        "@import/**/'//cdn.example.com/a.css';",
        "p { background: image-set('https://cdn.example.com/a.png' 1x) }",
        r'@import "https:\2f\2f cdn.example.com/a.css";',
        'p::after { content: "/*" } @import "https://cdn.example.com/a.css"; /* */',
    ],
)
def test_a_linked_stylesheet_that_loads_from_another_host_is_found(
    stylesheet: Path, css: str
) -> None:
    stylesheet.write_text(css)

    [problem] = check_no_other_host(LINKED, POLICY)

    assert problem.startswith("/static/made-up.css loads ")
    assert "//cdn.example.com/a." in problem


def test_a_stylesheet_that_loads_only_from_open_is_fine(stylesheet: Path) -> None:
    stylesheet.write_text(
        "/* See https://example.com/ */\n"
        '@import "other.css"; @import url(http://testserver/static/b.css);\n'
        "p { background: url(../img/a.png) }\n"
        "p { background: url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org"
        "/2000/svg'%3E\") }\n"
        "p { background: url(data:image/svg+xml;base64,AA//example) }\n"
    )

    assert check_no_other_host(LINKED, POLICY) == []


@pytest.mark.parametrize("content", ["0; https://example.com/", "60"])
def test_any_meta_refresh_is_found(content: str) -> None:
    """The dashboard's own refresh has to send its header (OD27)."""
    html = f'<meta http-equiv="refresh" content="{content}">'

    assert check_no_other_host(html, POLICY) == [
        f"the page loads by a meta refresh: {content}"
    ]


def test_a_policy_without_a_default_is_found() -> None:
    policy = {"Content-Security-Policy": "script-src 'self'"}

    assert check_no_other_host("", policy) == ["the policy has no default-src"]


def test_a_policy_that_names_a_host_is_found() -> None:
    policy = "default-src 'self'; script-src 'self' https://cdn.example.com"
    fine = '<a href="https://example.com/">Out</a><script src="/static/a.js"></script>'

    assert check_no_other_host(fine, {"Content-Security-Policy": policy}) == [
        "the policy allows https://cdn.example.com"
    ]
    assert check_no_other_host(fine, {}) == ["the page has no Content Security Policy"]


# Text that is fine


def test_ordinary_text_is_not_taken_for_personal_data(player: Player) -> None:
    for text in (
        "Page made: 2026-03-09 12:02:30 UTC. Last sample: 2026-03-09 12:00 UTC.",
        "Engine 1.1.0, config fedcba9876543210, 0.41 s",
        "1,234,567 waiting, 19,370 sent, at 19:37, 0.1937",
        "Singles 2, Doubles 1: we recommend a::before",
        f"{FIRST_ROW_ID}000 ms",
    ):
        assert find_personal_data(text) == [], text
