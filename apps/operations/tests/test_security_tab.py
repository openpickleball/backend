"""The Security tab: what OPEN refused, and what ends soon (#816, ADR 0165).
Made-up data only."""

import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.passkey_flows import stored_passkey
from apps.charts.components import Status
from apps.operations import registry, security_tab, services
from apps.operations.collectors import SECURITY_REASONS, SECURITY_TOTALS
from apps.operations.dashboard import Finding, Runbook, View, draw_charts
from apps.operations.models import Sample
from apps.operations.registry import SUPERUSERS, Cadence, Combine
from apps.operations.services import TimeRange, take_samples
from apps.operations.tabs import TABS
from apps.operations.tests.dashboard_privacy import page_url
from apps.outbound_http.client import RefusalReason
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import PartnerApplicationFactory
from apps.webhooks.tests.factories import WebhookEndpointFactory
from config import counters, operations, security_counts
from config.security_counts import OTHER, REASONS, Kind
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 3, 9, 12, 2, 30, tzinfo=UTC)
ELEVEN = datetime(2026, 3, 9, 11, tzinfo=UTC)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
NOTHING = {
    f"security_{name}": 0.0
    for name in (
        "failed_sign_ins",
        "failed_second_factors",
        "rate_limited",
        "partner_tokens",
        "token_exchanges",
        "exchange_callers",
        "api_tokens",
        "outbound",
        "admin_visits",
    )
}
[TAB] = [tab for tab in TABS if tab.slug == "security"]


@pytest.fixture(autouse=True)
def _set_up(monkeypatch: pytest.MonkeyPatch) -> None:
    cache.clear()
    monkeypatch.setattr(operations, "broker_queue_sizes", dict)


@pytest.fixture
def superuser() -> User:
    account: User = UserFactory.create(is_staff=True, is_superuser=True, mfa=True)
    return account


def _view(user: User, time_range: TimeRange = TimeRange.DAY, **values: Any) -> View:
    return View(user, time_range, **{"now": NOW, **values})


def _only(collector_of: str, monkeypatch: pytest.MonkeyPatch) -> None:
    one = [c for c in registry.collectors() if c.metrics[0].name == collector_of]
    monkeypatch.setattr(registry, "_collectors", one)


# The collector


@pytest.fixture
def _only_ours(monkeypatch: pytest.MonkeyPatch) -> None:
    _only("security_failed_sign_ins", monkeypatch)


def _count(at: datetime, monkeypatch: pytest.MonkeyPatch, *notes: Any) -> None:
    monkeypatch.setattr(security_counts, "_time", at.timestamp)
    security_counts.begin()
    security_counts.mark()
    for one in notes:
        security_counts.note(*one)
    security_counts.finish()


def _stored(at: datetime = ELEVEN) -> dict[str, float]:
    return {
        f"{metric} {label}".strip(): value
        for metric, label, value in Sample.objects.filter(at=at).values_list(
            "metric", "label", "value"
        )
    }


@pytest.mark.usefixtures("_only_ours")
def test_od8_an_hour_is_stored_after_it_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    _count(
        ELEVEN + 5 * timedelta(minutes=1),
        monkeypatch,
        (Kind.FAILED_SIGN_INS,),
        (Kind.FAILED_SIGN_INS,),
        (Kind.RATE_LIMITED, "login"),
        (Kind.RATE_LIMITED, "partner"),
        (Kind.RATE_LIMITED, "partner"),
        (Kind.OUTBOUND, "made up"),
    )

    take_samples(ELEVEN + timedelta(minutes=58))
    assert _stored() == {}

    take_samples(NOW)
    assert _stored() == {
        **NOTHING,
        "security_failed_sign_ins": 2,
        "security_rate_limited": 3,
        "security_rate_limited_by_reason login": 1,
        "security_rate_limited_by_reason partner": 2,
        "security_outbound": 1,
        "security_outbound_by_reason other": 1,
    }


@pytest.mark.usefixtures("_only_ours")
def test_od23_a_marked_hour_is_zero_and_another_is_a_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _count(ELEVEN, monkeypatch)

    take_samples(NOW)

    assert _stored() == NOTHING
    assert _stored(ELEVEN - HOUR) == {}


@pytest.mark.usefixtures("_only_ours")
def test_a_refusal_without_a_mark_is_a_gap(
    monkeypatch: pytest.MonkeyPatch, counter_store: CounterStore
) -> None:
    _count(ELEVEN, monkeypatch, (Kind.FAILED_SIGN_INS,))
    del counter_store.hashes[security_counts._key(ELEVEN.timestamp())]["ticks"]

    take_samples(NOW)

    assert _stored() == {}


def test_only_superusers_may_see_the_metrics() -> None:
    metrics = [
        metric for metric in registry.metrics() if metric.name.startswith("security_")
    ]

    assert len(metrics) == 14
    assert {(m.seen_by, m.cadence, m.combine, m.finished) for m in metrics} == {
        (SUPERUSERS, Cadence.HOUR, Combine.TOTAL, True)
    }
    assert {m.name for m in metrics if m.ranking} == {
        f"security_{kind}_by_reason" for kind in Kind if REASONS[kind]
    }


# The readable names


def test_every_reason_has_a_readable_name_of_its_own() -> None:
    for kind, reasons in REASONS.items():
        if reasons:
            names = security_tab.REASON_NAMES[kind]
            assert names.keys() == set(reasons)
            assert len(set(names.values())) == len(names)
    assert set(REASONS[Kind.OUTBOUND]) == {*RefusalReason, OTHER}


# The usual range


def _history(values: dict[Kind, float], days: int = 12) -> None:
    Sample.objects.bulk_create(
        Sample(metric=SECURITY_TOTALS[kind].name, at=ELEVEN - n * HOUR, value=value)
        for kind, value in values.items()
        for n in range(3, days * 24)
    )


def _newest(kind: Kind, *values: float) -> None:
    """The last finished hours, the newest first."""
    for n, value in enumerate(values):
        Sample.objects.create(
            metric=SECURITY_TOTALS[kind].name, at=ELEVEN - n * HOUR, value=value
        )


def _chart(view: View, chart_id: str = "failed-sign-ins") -> Any:
    [chart] = [chart for chart in TAB.charts if chart.id == chart_id]
    [drawn] = draw_charts([chart], view)
    return drawn


@pytest.fixture
def _at_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(timezone, "now", lambda: NOW)


@pytest.mark.usefixtures("_at_now")
@pytest.mark.parametrize("time_range", [TimeRange.DAY, TimeRange.WEEK])
def test_a_chart_by_the_hour_shows_the_usual_range(
    superuser: User, time_range: TimeRange
) -> None:
    _history({Kind.FAILED_SIGN_INS: 4})
    _newest(Kind.FAILED_SIGN_INS, 90, 5, 6)

    drawn = _chart(_view(superuser, time_range))

    assert [series.label for series in drawn.series] == [
        "Failed sign-ins",
        "Usual, low",
        "Usual, high",
    ]
    counted, low, high = (series.points for series in drawn.series)
    assert [point.value for point in counted[-3:]] == [6, 5, 90]
    assert {point.value for point in (*low, *high)} == {4}
    assert [p.at for p in counted] == [p.at for p in low] == [p.at for p in high]
    assert not any(point.incomplete for point in (*low, *high))


@pytest.mark.usefixtures("_at_now")
def test_an_hour_without_a_usual_range_yet_is_a_gap(superuser: User) -> None:
    _history({Kind.FAILED_SIGN_INS: 4}, days=1)
    for day in range(1, 12):
        Sample.objects.get_or_create(
            metric="security_failed_sign_ins",
            label="",
            at=ELEVEN - day * DAY,
            defaults={"value": 4},
        )

    _newest(Kind.FAILED_SIGN_INS, 1, 1, 1)

    _, low, _ = _chart(_view(superuser)).series

    known = [point.at.hour for point in low.points if point.value is not None]
    assert known == [11]


@pytest.mark.usefixtures("_at_now")
def test_without_any_usual_range_the_chart_has_one_line(superuser: User) -> None:
    _history({Kind.FAILED_SIGN_INS: 4}, days=5)

    assert len(_chart(_view(superuser)).series) == 1


@pytest.mark.usefixtures("_at_now")
@pytest.mark.parametrize("time_range", [TimeRange.MONTH, TimeRange.YEAR])
def test_a_longer_step_has_no_usual_range(
    superuser: User, time_range: TimeRange, monkeypatch: pytest.MonkeyPatch
) -> None:
    _history({Kind.FAILED_SIGN_INS: 4})
    monkeypatch.setattr(services, "read_usual", None)

    assert len(_chart(_view(superuser, time_range)).series) == 1


@pytest.mark.usefixtures("_at_now")
def test_a_failed_read_of_the_range_leaves_the_chart(
    superuser: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: Any) -> None:
        raise OSError("made-up host")

    _history({Kind.FAILED_SIGN_INS: 4})
    monkeypatch.setattr(services, "read_usual", broken)

    drawn = _chart(_view(superuser))

    assert drawn.available
    assert len(drawn.series) == 1


@pytest.mark.usefixtures("_at_now")
def test_the_range_is_read_once_and_only_when_asked_for(
    superuser: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    read = services.read_usual

    def counted(names: Iterable[str], now: datetime) -> Any:
        calls.append(set(names))
        return read(names, now)

    monkeypatch.setattr(services, "read_usual", counted)
    [other] = [tab for tab in TABS if tab.slug == "delivery"]
    draw_charts(other.charts, _view(superuser))
    assert calls == []

    view = _view(superuser)
    draw_charts(TAB.charts, view)
    TAB.find(view)
    # And the two other hourly totals without labels.
    names = {metric.name for metric in SECURITY_TOTALS.values()}
    assert calls == [names | {"matches_recorded_by_hour", "webhook_retries"}]


def test_there_is_a_chart_for_each_kind_and_none_on_the_overview() -> None:
    assert [chart.metric for chart in TAB.charts] == [
        SECURITY_TOTALS[kind].name for kind in Kind
    ]
    assert all(chart.usual and not chart.on_overview for chart in TAB.charts)


# The judge


def _judged(superuser: User) -> Finding | None:
    return TAB.find(_view(superuser))


def test_nothing_counted_is_not_ok(superuser: User) -> None:
    _history({Kind.FAILED_SIGN_INS: 4})

    assert _judged(superuser) == Finding(
        Status.QUIET, "Nothing was counted in the last 3 hours."
    )


def test_a_usual_hour_is_ok(superuser: User) -> None:
    _history({Kind.FAILED_SIGN_INS: 100})
    _newest(Kind.FAILED_SIGN_INS, 300, 0, 120)

    assert _judged(superuser) == Finding(
        Status.OK, "No count was far above its usual range in the last 3 hours."
    )


@pytest.mark.parametrize("hours_ago", [0, 1, 2])
def test_a_spike_is_a_warning_for_three_hours(superuser: User, hours_ago: int) -> None:
    _history({Kind.FAILED_SIGN_INS: 12, Kind.OUTBOUND: 1})
    values = [0.0, 0.0, 0.0]
    values[hours_ago] = 1240
    _newest(Kind.FAILED_SIGN_INS, *values)
    _newest(Kind.OUTBOUND, 2, 2, 2)

    assert _judged(superuser) == Finding(
        Status.WARNING,
        "Far above the usual range: failed sign-ins (1,240 in one hour, "
        "usually up to 12).",
        Runbook.SECURITY_SPIKE,
    )


def test_an_older_spike_is_over(superuser: User) -> None:
    _history({Kind.FAILED_SIGN_INS: 12})
    Sample.objects.filter(at=ELEVEN - 3 * HOUR).update(value=1000)
    _newest(Kind.FAILED_SIGN_INS, 1, 1, 1)

    found = _judged(superuser)
    assert found is not None
    assert found.status is Status.OK


@pytest.mark.parametrize(
    ("usual", "count", "status"),
    [
        (0, 29, Status.OK),
        (0, 30, Status.WARNING),
        (10, 30, Status.OK),
        (10, 31, Status.WARNING),
    ],
)
def test_the_limits_of_a_spike(
    superuser: User, usual: float, count: float, status: Status
) -> None:
    _history({Kind.ADMIN_VISITS: usual})
    _newest(Kind.ADMIN_VISITS, count)

    found = _judged(superuser)
    assert found is not None
    assert found.status is status


def test_a_spike_before_there_is_a_usual_range(superuser: User) -> None:
    _newest(Kind.ADMIN_VISITS, 40)
    _newest(Kind.PARTNER_TOKENS, 2, 50)

    assert _judged(superuser) == Finding(
        Status.WARNING,
        "Far above the usual range: refused partner tokens (50 in one hour), "
        "refused admin visits (40 in one hour).",
        Runbook.SECURITY_SPIKE,
    )


def test_a_failed_read_is_unavailable(
    superuser: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: Any) -> None:
        raise OSError("made-up host")

    monkeypatch.setattr(services, "read_samples", broken)

    found = _judged(superuser)
    assert found is not None
    assert found.status is Status.UNAVAILABLE


@pytest.mark.parametrize(
    ("count", "status"), [(29, Status.OK), (30, Status.UNAVAILABLE)]
)
def test_few_refusals_are_ok_without_the_usual_range(
    superuser: User, monkeypatch: pytest.MonkeyPatch, count: int, status: Status
) -> None:
    def broken(*args: Any) -> None:
        raise OSError("made-up host")

    _newest(Kind.FAILED_SIGN_INS, count)
    monkeypatch.setattr(services, "read_usual", broken)

    found = _judged(superuser)
    assert found is not None
    assert found.status is status


def test_the_runbook_has_the_step_and_links_to_incident_response() -> None:
    root = Path(django_settings.BASE_DIR)
    runbook = (root / "docs/runbook.md").read_text()
    [step] = re.findall(
        r"^### Sign-in failures or refused requests spike\n(.*?)(?=^##)",
        runbook,
        re.MULTILINE | re.DOTALL,
    )

    assert "(security/incident-response.md)" in step
    assert (root / "docs/security/incident-response.md").exists()


# The facts


def _facts(view: View) -> dict[str, str]:
    return {row.title: row.value.text for row in TAB.read_facts(view)}


def test_staff_with_and_without_two_factor_are_two_counts(superuser: User) -> None:
    UserFactory.create(is_staff=True, mfa=True)
    UserFactory.create(is_staff=True, mfa=False)
    UserFactory.create(is_staff=False, is_superuser=True, mfa=False)
    UserFactory.create(is_staff=True, mfa=False)
    UserFactory.create(is_staff=True, mfa=False, is_active=False)
    UserFactory.create(is_staff=True, mfa=True, is_active=False)
    UserFactory.create(mfa=True)
    UserFactory.create()

    facts = _facts(_view(superuser))

    assert facts["Staff with two-factor"] == "2"
    assert facts["Staff without two-factor"] == "3"


@pytest.mark.parametrize("required", [False, True], ids=["off", "on"])
def test_staff_without_a_passkey_are_counted_whatever_the_setting(
    superuser: User, settings: Any, required: bool
) -> None:
    """A superuser sees who would lose the admin before it is required (#979)."""
    settings.ADMIN_WEBAUTHN_ORIGIN = "https://api.example.org"
    settings.ADMIN_REQUIRE_PASSKEY = required
    assert _facts(_view(superuser))["Staff without a passkey"] == "1"

    stored_passkey(UserFactory.create(is_staff=True, mfa=True))
    stored_passkey(UserFactory.create(is_superuser=True, mfa=False))
    stored_passkey(superuser)
    UserFactory.create(is_staff=True, mfa=True)
    UserFactory.create(is_superuser=True, mfa=False)
    UserFactory.create(is_staff=True, mfa=True, is_active=False)
    UserFactory.create(mfa=True)

    assert _facts(_view(superuser))["Staff without a passkey"] == "2"


SECRETS = "Oldest partner secret being replaced"


def _replacing(app: timedelta | None, endpoint: timedelta | None) -> None:
    if app is not None:
        row = PartnerApplicationFactory.create()
        PartnerApplication.objects.filter(pk=row.pk).update(
            previous_client_secret="made-up",
            previous_client_secret_expires_at=NOW + app,
        )
    if endpoint is not None:
        WebhookEndpointFactory.create(
            previous_secret="made-up", previous_secret_expires_at=NOW + endpoint
        )


@pytest.mark.parametrize(
    ("app", "endpoint", "text"),
    [
        (None, None, "none"),
        (3 * DAY + HOUR, None, "ends in 3 days"),
        (3 * DAY + HOUR, DAY, "ends in 1 day"),
        (5 * HOUR, DAY, "ends in less than a day"),
        # One that has ended stays on its row.
        (-HOUR, None, "none"),
        (-HOUR, 2 * DAY, "ends in 2 days"),
    ],
)
def test_the_first_replaced_secret_to_end(
    superuser: User, app: timedelta | None, endpoint: timedelta | None, text: str
) -> None:
    _replacing(app, endpoint)

    assert _facts(_view(superuser))[SECRETS] == text


def test_a_revoked_secret_does_not_count(superuser: User) -> None:
    PartnerApplicationFactory.create()
    WebhookEndpointFactory.create()

    assert _facts(_view(superuser))[SECRETS] == "none"


CERTIFICATE = "Valkey's certificate"


def _connected(
    monkeypatch: pytest.MonkeyPatch, certificate: dict[str, str]
) -> list[str]:
    """A made-up connection. Returns what was done to it."""
    did = ["opened"]
    connection = SimpleNamespace(
        _sock=SimpleNamespace(getpeercert=lambda: certificate),
        disconnect=lambda: did.append("closed"),
    )
    pool = SimpleNamespace(get_connection=lambda: connection)
    monkeypatch.setattr(
        counters, "_connect", lambda seconds: SimpleNamespace(connection_pool=pool)
    )
    return did


@pytest.mark.parametrize(
    ("ends", "text"),
    [
        ("Apr 18 12:02:30 2026 GMT", "ends in 40 days"),
        ("Mar 10 11:00:00 2026 GMT", "ends in less than a day"),
        ("Mar  9 12:00:00 2026 GMT", "ended"),
    ],
)
def test_the_days_until_valkeys_certificate_ends(
    superuser: User,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    ends: str,
    text: str,
) -> None:
    settings.REDIS_URL = "rediss://:made-up@valkey.example.org:25061/0"
    did = _connected(monkeypatch, {"notAfter": ends})

    assert _facts(_view(superuser))[CERTIFICATE] == text
    assert did == ["opened", "closed"]


def test_a_certificate_that_cannot_be_read_is_unavailable(
    superuser: User, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.REDIS_URL = "rediss://:made-up@valkey.example.org:25061/0"
    did = _connected(monkeypatch, {})

    assert _facts(_view(superuser))[CERTIFICATE] == "unavailable"
    assert did == ["opened", "closed"]


def test_a_valkey_without_tls_has_no_certificate(
    superuser: User, settings: Any
) -> None:
    settings.REDIS_URL = "redis://localhost:6379/0"

    assert _facts(_view(superuser))[CERTIFICATE] == "no TLS here"


def test_a_refresh_does_not_read_the_certificate_again(
    superuser: User, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.REDIS_URL = "rediss://:made-up@valkey.example.org:25061/0"
    refresh = _view(superuser, background=True)
    assert _facts(refresh)[CERTIFICATE] == "Load the page again to check"

    _connected(monkeypatch, {"notAfter": "Apr 18 12:02:30 2026 GMT"})
    _facts(_view(superuser))
    monkeypatch.setattr(counters, "_connect", None)

    refresh = _view(superuser, background=True)
    assert _facts(refresh)[CERTIFICATE] == "ends in 40 days"


# The reasons


def test_the_reasons_of_each_kind_highest_first(
    superuser: User, client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(timezone, "now", lambda: NOW)
    for kind, label, value in [
        (Kind.RATE_LIMITED, "login", 1200),
        (Kind.RATE_LIMITED, "partner", 3000),
        (Kind.ADMIN_VISITS, "not_staff", 7),
    ]:
        Sample.objects.create(
            metric=SECURITY_REASONS[kind].name, label=label, at=ELEVEN, value=value
        )

    [section] = TAB.read_sections(_view(superuser))

    tables = {table.title: table.rows for table in section.context["tables"]}
    assert tables == {
        "Requests over a limit": [
            ("Partner requests", "3,000"),
            ("Sign-in", "1,200"),
        ],
        "Refused partner tokens": [],
        "Failed token exchanges": [],
        "Refused outbound requests": [],
        "Refused admin visits": [("Not a staff Account", "7")],
    }


# Who may see it


@pytest.mark.parametrize("kind", ["staff", "moderator", "every permission"])
def test_od26_only_superusers_get_the_tab(client: Client, kind: str) -> None:
    account: User = UserFactory.create(is_staff=True, mfa=True)
    if kind == "moderator":
        account.user_permissions.add(
            Permission.objects.get(codename="moderate_match"),
            Permission.objects.get(codename="view_match"),
        )
    elif kind == "every permission":
        account.user_permissions.set(Permission.objects.all())
    client.force_login(account)

    overview = client.get(page_url()).content.decode()

    assert "Release" in overview
    assert "security" not in overview.lower()
    for time_range in TimeRange:
        assert client.get(page_url("security", time_range)).status_code == 403


def test_a_superuser_gets_the_tab(client: Client, superuser: User) -> None:
    client.force_login(superuser)

    assert "/operations/security/" in client.get(page_url()).content.decode()
    for time_range in TimeRange:
        response = client.get(page_url("security", time_range))
        assert response.status_code == 200
        assert "Refusals by reason" in response.content.decode()
