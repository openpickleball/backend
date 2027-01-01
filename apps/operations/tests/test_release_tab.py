"""The Release tab (#817, ADR 0165: OD2, OD3, OD12, OD31): what runs, its
versions, and its settings, without the value of any. Made-up data only."""

import json
import platform
import re
import socket
from base64 import urlsafe_b64encode
from collections.abc import Callable, Iterator
from datetime import timedelta
from html import unescape
from typing import Any

import django
import pytest
from django.conf import settings as django_settings
from django.core.cache import cache
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.charts.components import Status
from apps.operations import registry, release_tab
from apps.operations.dashboard import Finding, Runbook, View
from apps.operations.models import ReleaseKind, ReleaseMarker, Sample
from apps.operations.release_tab import SERVICES, SWITCHES
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS
from apps.operations.tests.dashboard_privacy import FRAGMENT, REFRESH, fake_broker
from apps.outbound_http import client as outbound
from config import operations
from config.status_page_alert import LAST_CHECK_CACHE_KEY

pytestmark = pytest.mark.django_db

A = "a1" * 20
B = "b2" * 20
MINUTE = timedelta(minutes=1)
WEB, WORKER = ReleaseKind.WEB, ReleaseKind.WORKER
SECRET = "made-up-secret"
COMMIT_URL = "https://github.com/openpickleball/backend/commit/"


@pytest.fixture(autouse=True)
def _broker(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    fake_broker(monkeypatch)
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def staff_client(client: Client) -> Client:
    """Staff without any permission, who may see the whole tab (OD26)."""
    client.force_login(UserFactory.create(is_staff=True))
    return client


def _down(*args: Any, **kwargs: Any) -> Any:
    raise ConnectionError(f"{SECRET} host and port")


def _marker(kind: ReleaseKind, value: str = A, ago: timedelta = MINUTE) -> None:
    ReleaseMarker.objects.create(kind=kind, value=value, at=timezone.now() - ago)


def _find(**view: Any) -> Finding:
    [tab] = [tab for tab in TABS if tab.slug == "release"]
    user: User = UserFactory.create(is_staff=True)
    found = tab.find(View(user, TimeRange.DAY, **view))
    assert found is not None
    return found


def _url(tab: str = "release") -> str:
    if not tab:
        return reverse("admin:operations")
    return reverse("admin:operations_tab", args=[tab])


def _html(client: Client, tab: str = "release", **kwargs: Any) -> str:
    response = client.get(_url(tab), **kwargs)
    assert response.status_code == 200
    return response.content.decode()


def _part(html: str, name: str) -> str:
    """The HTML of one part of the tab."""
    found = re.search(rf'<div class="module" id="ops-{name}">.*?</div>', html, re.S)
    assert found, name
    return found.group()


def _rows(html: str, name: str) -> dict[str, str]:
    """The text of each row of one part, by its first cell."""
    return {
        title: " ".join(re.sub(r"<[^>]+>", " ", rest).split())
        for title, rest in re.findall(
            r'<th scope="row">([^<]+)</th>(.*?)</tr>', _part(html, name), re.S
        )
    }


# What runs


def test_the_tab_shows_both_commits_with_a_link_and_a_time(
    staff_client: Client, settings: Any
) -> None:
    settings.SENTRY_RELEASE = A
    _marker(WEB, ago=3 * MINUTE)
    _marker(WORKER, B, ago=2 * MINUTE)

    html = _html(staff_client)
    rows = _rows(html, "running-release")

    assert list(rows) == ["Web", "Worker"]
    assert A in rows["Web"]
    assert "3 minutes ago" in rows["Web"]
    assert B in rows["Worker"]
    assert "2 minutes ago" in rows["Worker"]
    for commit in (A, B):
        assert (
            f'<a href="{COMMIT_URL}{commit}" target="_blank"'
            f' rel="noopener noreferrer">{commit}</a>'
        ) in html


def test_a_version_has_no_link(staff_client: Client, settings: Any) -> None:
    settings.SENTRY_RELEASE = "v1.2.3"
    _marker(WEB, "v1.2.3")

    html = _html(staff_client)

    assert "v1.2.3" in _rows(html, "running-release")["Web"]
    assert COMMIT_URL not in html


def test_the_web_has_the_time_of_the_release_it_runs(
    staff_client: Client, settings: Any
) -> None:
    """Not that of a newer one, which another process has reported."""
    settings.SENTRY_RELEASE = A
    _marker(WEB, A, ago=50 * MINUTE)
    _marker(WEB, B, ago=2 * MINUTE)

    web = _rows(_html(staff_client), "running-release")["Web"]

    assert "50 minutes ago" in web


def test_a_release_that_no_process_has_reported_says_so(
    staff_client: Client, settings: Any
) -> None:
    settings.SENTRY_RELEASE = A

    rows = _rows(_html(staff_client), "running-release")

    assert rows["Web"] == f"{A} not reported yet"
    assert rows["Worker"] == "unknown not reported yet"


def test_a_release_of_another_shape_is_never_shown(
    staff_client: Client, settings: Any
) -> None:
    settings.SENTRY_RELEASE = SECRET

    html = _html(staff_client)

    assert "set, but not a commit or a version" in _part(html, "running-release")
    assert SECRET not in html
    assert "neither a commit nor a version" in _find().reason
    settings.SENTRY_RELEASE = None
    assert _rows(_html(staff_client), "running-release")["Web"].startswith("not set")


# The status of the tab


def test_the_same_release_everywhere_is_ok(settings: Any) -> None:
    settings.SENTRY_RELEASE = A
    _marker(WORKER)

    assert _find() == Finding(Status.OK, "The web and the worker run release a1a1a1a.")


def test_no_release_is_ok(settings: Any) -> None:
    settings.SENTRY_RELEASE = None
    _marker(WORKER)

    assert _find() == Finding(Status.OK, "No release is set.")


def test_another_release_on_the_worker_is_a_warning(
    staff_client: Client, settings: Any
) -> None:
    settings.SENTRY_RELEASE = A
    _marker(WORKER, A, ago=9 * MINUTE)
    _marker(WORKER, B)

    found = _find()

    assert (found.status, found.runbook) == (Status.WARNING, Runbook.RELEASE)
    assert "a1a1a1a" in found.reason
    assert "b2b2b2b" in found.reason
    assert "5 minutes" in found.reason
    # On the overview too.
    tile = re.search(r'id="tile-release".*?</div>', _html(staff_client, ""), re.S)
    assert tile
    assert "Warning" in tile.group()
    assert found.reason in tile.group()


def test_a_worker_that_has_not_reported_is_a_warning(settings: Any) -> None:
    settings.SENTRY_RELEASE = A
    _marker(WEB)

    found = _find()

    assert (found.status, found.runbook) == (Status.WARNING, Runbook.RELEASE)
    assert "not reported" in found.reason


def test_a_migration_that_is_not_applied_is_a_problem_first(settings: Any) -> None:
    settings.SENTRY_RELEASE = A
    _marker(WORKER, B)
    newest = MigrationRecorder.Migration.objects.filter(app="operations").latest("name")
    newest.delete()

    assert _find() == Finding(
        Status.PROBLEM, "Migrations not applied: 1.", Runbook.RELEASE
    )


@pytest.mark.parametrize(("minutes", "late"), [(89, False), (91, True)])
def test_an_old_status_page_check_is_a_warning(
    settings: Any, minutes: int, late: bool
) -> None:
    settings.SENTRY_RELEASE = None
    settings.STATUS_CHECKS_ALERT_ENABLED = True
    cache.set(LAST_CHECK_CACHE_KEY, timezone.now() - minutes * MINUTE)

    found = _find()

    assert found.status is (Status.WARNING if late else Status.OK)
    assert found.runbook == (Runbook.STATUS_CHECKS if late else "")
    settings.STATUS_CHECKS_ALERT_ENABLED = False
    assert _find().status is Status.OK


def test_a_failed_read_hides_nothing_that_is_known(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.SENTRY_RELEASE = A
    monkeypatch.setattr(operations, "unapplied_migrations", _down)
    _marker(WORKER, B)

    assert _find().status is Status.WARNING
    _marker(WORKER, A, ago=0 * MINUTE)
    assert _find().status is Status.UNAVAILABLE


def test_a_refresh_without_a_kept_count_is_no_failure(settings: Any) -> None:
    settings.SENTRY_RELEASE = A
    _marker(WORKER)

    assert _find(background=True).status is Status.OK


# The facts


def test_the_migrations_are_counted_on_a_page_load_only(
    staff_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    count = operations.unapplied_migrations

    def counted() -> int:
        calls.append(1)
        return count()

    monkeypatch.setattr(operations, "unapplied_migrations", counted)
    title = "Migrations not applied"

    before = _rows(_html(staff_client, headers=REFRESH), "facts")[title]
    assert before == "Load the page again to check"
    assert not calls
    loaded = _rows(_html(staff_client), "facts")[title]
    assert re.fullmatch(r"0, checked \d\d:\d\d UTC", loaded)
    assert _rows(_html(staff_client, headers=REFRESH), "facts")[title] == loaded
    assert len(calls) == 1


def test_a_count_that_failed_is_unavailable_on_a_refresh_too(
    staff_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    title = "Migrations not applied"
    with monkeypatch.context() as patch:
        patch.setattr(operations, "unapplied_migrations", _down)
        assert _rows(_html(staff_client), "facts")[title] == "unavailable"

    # It works again, but a refresh shows what the page load kept.
    refreshed = _rows(_html(staff_client, headers=REFRESH), "facts")[title]
    assert refreshed == "unavailable"
    assert _rows(_html(staff_client), "facts")[title].startswith("0, checked")


def test_the_last_status_page_check(staff_client: Client, settings: Any) -> None:
    def fact() -> str:
        rows = _rows(_html(staff_client), "facts")
        return rows["Last successful status page check"]

    settings.STATUS_CHECKS_ALERT_ENABLED = False
    cache.set(LAST_CHECK_CACHE_KEY, timezone.now() - 7 * MINUTE)
    assert fact() == "Not checked"
    settings.STATUS_CHECKS_ALERT_ENABLED = True
    assert "7 minutes ago" in fact()
    cache.set(LAST_CHECK_CACHE_KEY, SECRET)
    assert fact() == "unavailable"
    cache.delete(LAST_CHECK_CACHE_KEY)
    assert fact() == "none known"


# The versions


def test_the_tab_shows_each_version(staff_client: Client) -> None:
    rows = _rows(_html(staff_client), "versions")

    assert list(rows) == [
        "Python",
        "Django",
        "Postgres",
        "Valkey",
        "Celery",
        "Rating engine",
        "Rating spec",
        "Parameter set",
    ]
    assert rows["Python"] == platform.python_version()
    assert rows["Django"] == django.get_version()
    major = connection.pg_version // 10000  # type: ignore[attr-defined]
    assert re.fullmatch(rf"{major}\.\d+", rows["Postgres"])
    assert rows["Valkey"] == "8.1.4"
    assert rows["Rating spec"] == django_settings.OPEN_RATING_SPEC_VERSION
    assert re.fullmatch(
        rf"{django_settings.OPEN_ENGINE_PARAMETER_SET}, fingerprint [0-9a-f]{{16}}",
        rows["Parameter set"],
    )
    for name in ("Celery", "Rating engine"):
        assert re.match(r"\d+\.\d+", rows[name])


@pytest.mark.parametrize(
    ("title", "target", "name"),
    [
        ("Postgres", release_tab, "_postgres_version"),
        ("Valkey", operations, "valkey_version"),
        ("Rating engine", release_tab, "engine_version"),
        ("Parameter set", release_tab, "live_config"),
    ],
)
def test_a_version_that_cannot_be_read_leaves_the_others(
    staff_client: Client,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    title: str,
    target: Any,
    name: str,
) -> None:
    monkeypatch.setattr(target, name, _down)

    rows = _rows(_html(staff_client), "versions")

    assert [row for row, text in rows.items() if text == "unavailable"] == [title]
    assert SECRET not in caplog.text


def test_a_refresh_does_not_ask_valkey_for_its_version(
    staff_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def version() -> str:
        calls.append(1)
        return "8.1.4"

    monkeypatch.setattr(operations, "valkey_version", version)
    before = _rows(_html(staff_client, headers=REFRESH), "versions")["Valkey"]
    assert before == "Load the page again to check"
    _html(staff_client)
    after = _rows(_html(staff_client, headers=REFRESH), "versions")["Valkey"]

    assert after == "8.1.4"
    assert len(calls) == 1


def test_with_valkey_down_only_its_own_parts_are_unavailable(
    staff_client: Client, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing waits for it a second time."""
    settings.STATUS_CHECKS_ALERT_ENABLED = True
    waits: list[int] = []
    monkeypatch.setattr(operations, "_read_heartbeat", _down)
    monkeypatch.setattr(operations, "valkey_version", lambda: waits.append(1))

    html = _html(staff_client)

    assert _rows(html, "versions")["Valkey"] == "unavailable"
    facts = _rows(html, "facts")
    assert facts["Last successful status page check"] == "unavailable"
    assert facts["Migrations not applied"].startswith("0, checked")
    assert not waits


def test_with_the_markers_unreadable_the_other_parts_show(
    staff_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(release_tab, "newest_marker", _down)

    html = _html(staff_client)

    assert "<p>unavailable</p>" in _part(html, "running-release")
    assert _rows(html, "versions")["Django"] == django.get_version()


# The switches and services


S3 = {"BACKEND": "storages.backends.s3.S3Storage"}
POLICY = {"DIRECTIVES": {"default-src": ["'self'"]}}
RESEND = "anymail.backends.resend.EmailBackend"
FLAGS: dict[str, Callable[[Any, bool], None]] = {
    "Debug mode": lambda s, on: setattr(s, "DEBUG", on),
    "Partner sandbox": lambda s, on: setattr(s, "OPEN_SANDBOX", on),
    "Content Security Policy enforced": lambda s, on: setattr(
        s, "CONTENT_SECURITY_POLICY", POLICY if on else None
    ),
    "Database connection pool": lambda s, on: setattr(s, "DATABASE_POOLED", on),
    "Sentry logs": lambda s, on: setattr(s, "SENTRY_ENABLE_LOGS", on),
    "Status page check alert": lambda s, on: setattr(
        s, "STATUS_CHECKS_ALERT_ENABLED", on
    ),
    "Sign in with Google": lambda s, on: setattr(
        s, "SOCIALACCOUNT_PROVIDERS", {"google": {}} if on else {"facebook": {}}
    ),
    "Sign in with Facebook": lambda s, on: setattr(
        s, "SOCIALACCOUNT_PROVIDERS", {"facebook": {}} if on else {"google": {}}
    ),
}
NEEDED: dict[str, Callable[[Any, bool], None]] = {
    "Sentry": lambda s, on: setattr(s, "SENTRY_DSN", SECRET if on else ""),
    "Email": lambda s, on: setattr(s, "EMAIL_BACKEND", RESEND if on else CONSOLE),
    "Picture storage": lambda s, on: setattr(
        s,
        "STORAGES",
        {**s.STORAGES, "profile_pictures": S3 if on else s.STORAGES["default"]},
    ),
    "Push": lambda s, on: setattr(s, "VAPID_PRIVATE_KEY", SECRET if on else ""),
}
CONSOLE = "django.core.mail.backends.console.EmailBackend"


def test_od2_the_switches_and_services_are_fixed_lists() -> None:
    """Every one is tested below. A new one has to be added here."""
    assert [title for title, _ in SWITCHES] == list(FLAGS)
    assert [title for title, _ in SERVICES] == list(NEEDED)


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize("title", FLAGS)
def test_a_switch_is_on_or_off(
    staff_client: Client, settings: Any, title: str, on: bool
) -> None:
    FLAGS[title](settings, on)

    rows = _rows(_html(staff_client), "feature-switches")

    assert list(rows) == list(FLAGS)
    assert set(rows.values()) <= {"on", "off"}
    assert rows[title] == ("on" if on else "off")


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize("title", NEEDED)
def test_a_service_is_set_or_not_set(
    staff_client: Client, settings: Any, title: str, on: bool
) -> None:
    NEEDED[title](settings, on)

    rows = _rows(_html(staff_client), "optional-services")

    assert list(rows) == list(NEEDED)
    assert set(rows.values()) <= {"set", "not set"}
    assert rows[title] == ("set" if on else "not set")


@pytest.mark.parametrize(
    "backend",
    [
        "django.core.mail.backends.dummy.EmailBackend",
        "django.core.mail.backends.filebased.EmailBackend",
        "django.core.mail.backends.locmem.EmailBackend",
        "anymail.backends.console.EmailBackend",
        "anymail.backends.test.EmailBackend",
    ],
)
def test_email_that_goes_nowhere_is_not_set(
    staff_client: Client, settings: Any, backend: str
) -> None:
    settings.EMAIL_BACKEND = backend

    assert _rows(_html(staff_client), "optional-services")["Email"] == "not set"


def test_a_setting_outside_the_lists_does_not_appear(
    staff_client: Client, settings: Any
) -> None:
    settings.MADE_UP_ENABLED = True
    settings.MADE_UP_VALUE = SECRET

    html = _html(staff_client)

    assert "MADE_UP" not in html
    assert "made up" not in html.lower()
    assert SECRET not in html


# No value of a setting (criterion 7)

# Any setting whose name says that it may hold a secret, or an address with a
# password in it.
_MAY_HOLD_A_SECRET = re.compile(
    r"SECRET|KEY|TOKEN|PASSWORD|DSN|URL|CREDENTIAL|PRIVATE|SALT|AUTH"
    r"|DATABASES|CACHES|STORAGES|PROVIDERS|ANYMAIL|BROKER|RESULT_BACKEND"
)


Plant = Callable[[Any, pytest.MonkeyPatch, str], None]


def _nested(name: str, *path: str) -> Plant:
    """Put the secret in a dict of the settings, which stays the same one."""

    def plant(settings: Any, patch: pytest.MonkeyPatch, secret: str) -> None:
        target = getattr(settings, name)
        for key in path[:-1]:
            target = target[key]
        patch.setitem(target, path[-1], secret)

    return plant


def _whole(name: str, wrap: Callable[[str], Any] = str) -> Plant:
    def plant(settings: Any, patch: pytest.MonkeyPatch, secret: str) -> None:
        setattr(settings, name, wrap(secret))

    return plant


# Each setting that holds a secret, and how to put a made-up one in it.
HOLD_SECRETS: dict[str, Plant] = {
    "ANYMAIL": _nested("ANYMAIL", "RESEND_API_KEY"),
    "CACHES": _nested("CACHES", "default", "LOCATION"),
    "CELERY_BROKER_URL": _whole("CELERY_BROKER_URL", "redis://:{}@h:1/0".format),
    "DATABASES": _nested("DATABASES", "default", "PASSWORD"),
    "EMAIL_HOST_PASSWORD": _whole("EMAIL_HOST_PASSWORD"),
    "FIELD_ENCRYPTION_KEYS": _whole(
        "FIELD_ENCRYPTION_KEYS",
        lambda secret: [*django_settings.FIELD_ENCRYPTION_KEYS, secret],
    ),
    "REDIS_URL": _whole("REDIS_URL", "redis://:{}@h:1/0".format),
    "SECRET_KEY": _whole("SECRET_KEY"),
    "SECRET_KEY_FALLBACKS": _whole("SECRET_KEY_FALLBACKS", lambda secret: [secret]),
    "SENTRY_DSN": _whole("SENTRY_DSN", "https://{}@sentry.example.com/1".format),
    "SOCIALACCOUNT_PROVIDERS": _whole(
        "SOCIALACCOUNT_PROVIDERS",
        lambda secret: {
            name: {"APPS": [{"client_id": secret, "secret": secret, "key": ""}]}
            for name in ("google", "facebook")
        },
    ),
    "STORAGES": _whole(
        "STORAGES",
        lambda secret: {
            **django_settings.STORAGES,
            "profile_pictures": {**S3, "OPTIONS": {"secret_key": secret}},
        },
    ),
    "VAPID_PRIVATE_KEY": _whole("VAPID_PRIVATE_KEY"),
}
# The others whose name looks like it: names, options, and addresses that hold
# no password, and the key for development, which is in the code.
HOLD_NO_SECRET = {
    *("ABSOLUTE_URL_OVERRIDES", "ACCOUNT_REAUTHENTICATION_METHODS"),
    *("ADMIN_WEBAUTHN_ORIGIN", "ANYMAIL_REQUESTS_TIMEOUT", "AUTHENTICATION_BACKENDS"),
    *("AUTH_PASSWORD_VALIDATORS", "AUTH_USER_MODEL", "BACKEND_URL"),
    *("CACHE_MIDDLEWARE_KEY_PREFIX", "CELERY_BROKER_TRANSPORT"),
    *("CELERY_BROKER_TRANSPORT_OPTIONS", "CELERY_BROKER_USE_SSL"),
    *("CORS_URLS_REGEX", "DEVELOPMENT_SECRET_KEY", "EMAIL_SSL_KEYFILE"),
    *("FRONTEND_URL", "HEADLESS_FRONTEND_URLS", "HEADLESS_TOKEN_STRATEGY"),
    *("IGNORABLE_404_URLS", "LOGIN_REDIRECT_URL", "LOGIN_URL", "LOGOUT_REDIRECT_URL"),
    *("MEDIA_URL", "OAUTH2_PROVIDER", "OAUTH2_PROVIDER_APPLICATION_MODEL"),
    *("OAUTH2_PROVIDER_ACCESS_TOKEN_MODEL",),
    *("OAUTH_CONSENT_URL", "OAUTH_SIGN_IN_URL", "OPEN_PUBLIC_PROFILE_URL"),
    *("OPERATIONS_APP_PLATFORM_URL", "OPERATIONS_RUNBOOK_URL"),
    *("OPERATIONS_SENTRY_URL", "OPERATIONS_STATUS_URL", "PASSWORD_BREACH_API_URL"),
    *("PASSWORD_HASHERS", "ROOT_URLCONF", "STATIC_URL", "WEBAUTHN_ALLOWED_ORIGINS"),
    "WEBAUTHN_RP_ID",
    # Every address of the admin holds it, so staff know it.
    "ADMIN_URL",
}


def test_each_setting_that_may_hold_a_secret_is_known(settings: Any) -> None:
    """A new one fails here until it is in one of the two lists."""
    # A number, or None when it is not set. "VALKEY" holds the word "KEY".
    settings.OPERATIONS_VALKEY_MEMORY_GIB = 1
    found = {
        name
        for name in dir(django_settings)
        if name.isupper()
        and not name.startswith("_")
        and _MAY_HOLD_A_SECRET.search(name)
        # A number, a flag, or a pattern holds none.
        and not isinstance(getattr(django_settings, name), int | re.Pattern)
    }

    assert found == HOLD_SECRETS.keys() | HOLD_NO_SECRET


def test_no_page_shows_the_value_of_a_setting(
    client: Client, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Also a valid key for the encrypted fields.
    secret = urlsafe_b64encode(b"made-up-secret-made-up-secret-12").decode()
    for plant in HOLD_SECRETS.values():
        plant(settings, monkeypatch, secret)
    settings.SENTRY_RELEASE = secret
    settings.EMAIL_BACKEND = RESEND
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))

    pages = [
        _html(client, tab, headers=headers)
        for tab in ("release", "")
        for headers in ({}, FRAGMENT, REFRESH)
    ]

    assert set(_rows(pages[0], "optional-services").values()) == {"set"}
    for html in pages:
        assert secret not in unescape(html)
        assert "sentry.example.com" not in html


# No request to another host (criterion 9)


def test_od31_opening_the_tab_asks_no_other_host(
    staff_client: Client, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Postgres has its own driver, and Valkey is made up in tests. So any
    connection from Python would go elsewhere."""
    asked: list[object] = []

    def refuse(*args: Any, **kwargs: Any) -> Any:
        # A list too, since a check swallows the error.
        asked.append(args)
        raise ConnectionError

    monkeypatch.setattr(outbound, "request", refuse)
    for name in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, name, refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    settings.SENTRY_RELEASE = A
    settings.STATUS_CHECKS_ALERT_ENABLED = True

    for tab in ("release", ""):
        for headers in ({}, FRAGMENT, REFRESH):
            _html(staff_client, tab, headers=headers)

    assert not asked


# The charts of the real tabs


@pytest.mark.parametrize("tab", ["", *(tab.slug for tab in TABS if tab.charts)])
def test_od12_each_chart_of_a_page_holds_the_release(client: Client, tab: str) -> None:
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))
    at = timezone.now() - timedelta(hours=3)
    # Every label, because a chart can leave some of them out.
    Sample.objects.bulk_create(
        Sample(
            metric=metric.name,
            label=label,
            at=registry.floor(at, metric.cadence.value),
            value=1,
        )
        for metric in registry.metrics()
        if not metric.cadence.daily
        for label in metric.labels
    )
    _marker(WEB, ago=timedelta(hours=2))

    html = _html(client, tab)

    scripts = re.findall(
        r'<script id="([^"]+)" type="application/json">(.*?)</script>', html, re.S
    )
    drawn = {
        f"{chart.id}--data"
        for one in TABS
        for chart in one.charts
        # A metric of a day has no sample here, so its chart is empty.
        if not registry.get_metric(chart.metric).cadence.daily
        and (one.slug == tab if tab else chart.on_overview)
    }
    # A section can have a chart of its own, such as a ranking, which has no
    # time and so no release.
    charts = [json.loads(data) for id, data in scripts if id in drawn]
    assert len(charts) == len(drawn) > 0
    for chart in charts:
        assert [one["label"] for one in chart["markers"]] == ["Release a1a1a1a"]
