"""Shared pytest fixtures.

The plain `client` fixture (Django's test client, not logged in) comes from
pytest-django. `api_client` is django-ninja's test client for the real API in
`config/api.py`: it calls operations directly, so paths are relative to
/api/v1/ (`api_client.get("/openapi.json")`) and no middleware runs.
`Client.force_login` stands in for a whole login: it starts the session's
lifetime clocks (#100), and for an Account with MFA it also records that the session passed the second factor, as the real
MFA login does (ADR 0043), so tests of signed-in members and staff keep
testing what they did. Tests of the MFA rules use real logins.
`commit_after_each_request` sends queued email when each test client
request returns, as a commit would; tests that read allauth's emails use
it (the accounts tests always do). `breach_service` stands in for the
breached password service in every test, so none reaches the network.
`verification_network` does the same for the Organizer evidence checks'
web pages and DNS lookups (#373), `push_service` for web push (#369), and
`webhook_resolver` for the webhook URL check's name lookup (#84), and
`webhook_receiver` for sending a webhook event (#86).
The 30-day limit on a match's date played (#594) is off unless a test is
marked `match_age_limit`.
`--shard K/N` runs one part of the suite, as each CI shard job does (#606).
`counter_store` stands in for the Valkey of the task counters (#807).
`sentry_on` starts a real Sentry client that keeps what it sends in memory (#65).
`_no_request_counter_thread` starts every test with no counted request, and
without the thread that writes the counts (#808).
`_no_valkey_info` stands in for the answer of Valkey to `INFO` (#809).
`_throttle_clock_stands_still` fixes the API throttles' clock in every test,
so no window edge falls between two requests (#616).
`_totp_clock_stands_still` holds the TOTP clock in every test, so no 30-second
period edge falls between making a code and using it (#642).
`_no_cached_oauth_server` makes OPEN's OAuth views build their server again in
every test.
`_task_results_can_be_read` turns Celery's join flag off in every test, so
reading a task's result does not depend on the tests that ran before it (#146).
A test marked `operations_history` leaves no dead rows of the history it seeded
(#808, `apps/operations/tests/history.py`).
`django_db_setup` also turns autovacuum and JIT off in the test database, so a
query's plan does not depend on when autovacuum comes (#780).
"""

import time
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

import pytest
from celery.result import allow_join_result
from django.core.cache import cache
from django.db import connection
from django.test import Client
from ninja.testing import TestClient
from pytest_django import DjangoDbBlocker

from apps.accounts import breached
from apps.accounts.mfa import has_mfa
from apps.accounts.sessions import start_lifetime
from apps.accounts.tests.breach import FakeBreachService
from apps.accounts.tests.factories import UserFactory, hold_totp_clock
from apps.accounts.tests.headless import pass_mfa, run_on_commit_after_each_request
from apps.clubs import verification_checks
from apps.clubs.tests.network import FakeNetwork
from apps.emails import provider_limits
from apps.matches import services
from apps.matches.tests.digest import flush_digests_after_notices
from apps.notifications import push, subscriptions
from apps.notifications.tests.push_service import FakePushService
from apps.operations.tests.history import empty_the_tables
from apps.partners import client_documents
from apps.partners.tests.client_document_host import FakeDocumentHost
from apps.partners.views import RevokeTokenView, TokenView
from apps.webhooks import delivery as webhook_delivery
from apps.webhooks import services as webhook_services
from apps.webhooks.tests.receiver import FakeReceiver
from apps.webhooks.tests.resolver import FakeResolver
from config import counters, data_stores, request_counters
from config.api import api
from config.tests.counter_store import CounterStore
from config.tests.planner_statistics import turn_off_autovacuum, turn_off_jit
from config.tests.sentry_client import captured_sentry
from config.tests.sharding import parse_shard, shard_of
from config.tests.valkey_info import VALKEY_INFO
from config.throttling import MINUTE, FixedWindowThrottle

if TYPE_CHECKING:
    # Resolved to AUTH_USER_MODEL by the django-stubs plugin.
    from django.contrib.auth.models import _User


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--shard",
        metavar="K/N",
        help="Run only shard K of N. The N shards together run every test once.",
    )


def pytest_configure(config: pytest.Config) -> None:
    """Refuse a malformed --shard before any test is collected."""
    value = config.getoption("--shard")
    if value is not None:
        parse_shard(value)


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Keep only the tests of the shard that --shard names."""
    value = config.getoption("--shard")
    if value is None:
        return
    number, count = parse_shard(value)
    kept: list[pytest.Item] = []
    deselected: list[pytest.Item] = []
    for item in items:
        mine = shard_of(item.nodeid, count) == number
        (kept if mine else deselected).append(item)
    if deselected:
        config.hook.pytest_deselected(items=deselected)
    items[:] = kept


@pytest.fixture(scope="session")
def django_db_setup(
    django_db_setup: None,
    django_db_blocker: DjangoDbBlocker,
    pytestconfig: pytest.Config,
) -> Iterator[None]:
    """pytest-django's test database, with autovacuum and JIT off.

    Runs once in each pytest-xdist worker, on the worker's own database.
    """
    with django_db_blocker.unblock(), connection.cursor() as cursor:
        turn_off_autovacuum(cursor)
        turn_off_jit(cursor)
    pytestconfig.stash[_TEST_DATABASE] = django_db_blocker
    yield
    # Before pytest-django drops the test database: from then on the connection
    # is to the developer's own.
    del pytestconfig.stash[_TEST_DATABASE]


# Set only while the connection is to the test database.
_TEST_DATABASE = pytest.StashKey[DjangoDbBlocker]()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Iterator[None]:
    """Empty the operations tables after a test that seeded a history (#808).

    A hook and not a fixture: it has to run after the test's rollback. After the
    last test the database itself is gone, and nothing is left to empty.
    """
    yield
    blocker = item.config.stash.get(_TEST_DATABASE, None)
    if blocker is not None and item.get_closest_marker("operations_history"):
        with blocker.unblock():
            empty_the_tables()


@pytest.fixture
def user(db: None) -> "_User":
    """A made-up Account from UserFactory."""
    return UserFactory.create()


@pytest.fixture
def user_client(client: Client, user: "_User") -> Client:
    """Django's test client, logged in as `user`."""
    client.force_login(user)
    return client


@pytest.fixture
def api_client() -> TestClient:
    """django-ninja's test client for the real OPEN API, not logged in."""
    return TestClient(api)


@pytest.fixture
def commit_after_each_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run each test client request's on_commit callbacks when it returns.

    Queued email (ADR 0016) is sent after commit, and a test transaction
    never commits. With this fixture, an allauth email reaches
    ``mail.outbox`` by the time the response comes back.
    """
    run_on_commit_after_each_request(monkeypatch)


@pytest.fixture
def session_hold_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sign up as before #476: the details held in the session only.

    Sign-up then stores no ``SignupHold`` row, so verifying creates no
    Player and the Player create endpoint reads the session hold, as for a
    sign-up that started before the row existed (ADR 0094).
    """
    from apps.accounts import headless_views

    monkeypatch.setattr(headless_views, "store_signup_hold", lambda *args: None)


@pytest.fixture(autouse=True)
def _empty_cache() -> None:
    """Start every test with an empty cache (LocMemCache in tests).

    The daily email budget (#37, ADR 0127) counts every email in the
    cache, so without this a test's count would depend on the tests that
    ran before it in the same process.
    """
    cache.clear()


@pytest.fixture(autouse=True)
def counter_store(monkeypatch: pytest.MonkeyPatch) -> Iterator[CounterStore]:
    """The counters' Valkey, replaced for every test (#807, ADR 0165).

    No test reaches a developer's Valkey, and each starts with no counts.
    """
    store = CounterStore()
    # A busy computer may need longer than the real limits to run a thread.
    monkeypatch.setattr(counters, "WAIT_SECONDS", 5.0)
    monkeypatch.setattr(counters, "SLOW_SECONDS", 5.0)
    monkeypatch.setattr(counters, "_connect", lambda seconds: store)
    counters.forget()
    # What this process told in the last test is not told in this one (#955).
    provider_limits.forget()
    yield store
    counters.forget()


@pytest.fixture
def sentry_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Sentry with OPEN's options, which sends nothing out of the process (#65).

    ``config/tests/sentry_client.py`` reads what it would have sent.
    """
    with captured_sentry(monkeypatch):
        yield


@pytest.fixture(autouse=True)
def _no_request_counter_thread(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No thread counts between two tests, and none writes on its own (#808).

    A test that reads the counts calls ``request_counters.flush()``.
    """
    monkeypatch.setattr(request_counters, "start", lambda: None)
    request_counters.forget()
    yield
    request_counters.forget()


@pytest.fixture(autouse=True)
def _no_valkey_info(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test asks a developer's Valkey about its health (#809)."""
    monkeypatch.setattr(data_stores, "_read_info", lambda: VALKEY_INFO)


@pytest.fixture(autouse=True)
def _no_cached_oauth_server() -> None:
    """Start every test without a server cached on OPEN's OAuth views.

    django-oauth-toolkit stores the server on the view class at its first
    request, the token lifetime included. A test that overrides
    ``OAUTH2_PROVIDER`` would leave its server to the tests that run after
    it in the same process, and their tokens would get its lifetime.
    """
    for view in (TokenView, RevokeTokenView):
        # The class's own attribute only, and none before its first request.
        if "_oauthlib_core" in vars(view):
            delattr(view, "_oauthlib_core")


@pytest.fixture(autouse=True)
def _task_results_can_be_read() -> Iterator[None]:
    """Start every test with Celery's join flag off.

    Celery keeps one flag for the whole process, and while it is on,
    ``result.get()`` raises. A task run at once turns it on and then puts
    the old value back, so two that overlap in two threads, as in the
    webhook race tests, can leave it on. A test that reads a result later
    in the same process would then fail (#146).
    """
    with allow_join_result():
        yield


@pytest.fixture(autouse=True)
def _throttle_clock_stands_still(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fix every API throttle's clock at the middle of the current minute.

    With the real clock, a minute, hour, or day edge between two requests
    starts a new window, and a request that should be refused is allowed
    (#616). A test that sets a throttle's ``timer`` itself still wins: its
    own patch comes later, or is on a subclass or an instance.
    """
    now = time.time() // MINUTE * MINUTE + MINUTE / 2
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: now))


@pytest.fixture(autouse=True)
def _totp_clock_stands_still(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hold the TOTP clock at the middle of the current period.

    With the real clock, a period edge between ``totp_code()`` and
    allauth's check makes allauth refuse the code (#642). allauth's
    check and ``totp_code`` read the same held time, so ``offset_steps``
    still names the neighbouring periods.
    """
    hold_totp_clock(monkeypatch)


@pytest.fixture(autouse=True)
def _notice_digest_now(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Send the match notice digest right after each notice, unless the
    test is marked ``digest_waits`` (#37, ADR 0127).

    In production the notices wait for the hourly digest task. Tests of
    the notices themselves read each notice's email at once; tests of the
    digest mark themselves to see the wait.
    """
    if request.node.get_closest_marker("digest_waits") is None:
        flush_digests_after_notices(monkeypatch)


@pytest.fixture(autouse=True)
def _no_match_age_limit(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Turn off the 30-day limit on a match's date played, unless the test
    is marked ``match_age_limit`` (#594, ADR 0133).

    Many tests record matches through the services on fixed old dates, so
    the limit would refuse them as time passes. Here it is 100 years. A
    test of the rule, of a seed command, or of any new path that records
    matches marks itself, or it would not see the real rule.
    """
    if request.node.get_closest_marker("match_age_limit") is None:
        monkeypatch.setattr(services, "MATCH_MAX_AGE_DAYS", 36_500)


@pytest.fixture(autouse=True)
def breach_service(monkeypatch: pytest.MonkeyPatch) -> FakeBreachService:
    """The breached password service, replaced for every test (#100).

    No test reaches the network. It knows no breached password unless a
    test adds one (``breach_service.add(password)``).
    """
    service = FakeBreachService(original=breached.fetch_range)
    monkeypatch.setattr(breached, "fetch_range", service)
    return service


@pytest.fixture(autouse=True)
def verification_network(monkeypatch: pytest.MonkeyPatch) -> FakeNetwork:
    """The evidence checks' network, replaced for every test (#373).

    No test fetches a real page or asks a real nameserver. It answers only
    what a test sets (``verification_network.pages``, ``.records``, and
    ``.public_hosts``); anything else fails as a check would offline.
    """
    network = FakeNetwork()
    monkeypatch.setattr(verification_checks, "_fetch", network.fetch)
    monkeypatch.setattr(verification_checks, "_txt_strings", network.txt_strings)
    monkeypatch.setattr(
        verification_checks, "_public_destination", network.public_destination
    )
    return network


@pytest.fixture(autouse=True)
def push_service(monkeypatch: pytest.MonkeyPatch) -> FakePushService:
    """The web push services, replaced for every test (#369, ADR 0075).

    No test registers against a real host's addresses or sends a push. A
    POST is recorded and answered 201 unless a test queues other answers
    (``push_service.answers``).
    """
    service = FakePushService()
    monkeypatch.setattr(
        subscriptions, "_public_destination", service.public_destination
    )
    monkeypatch.setattr(push, "_post", service.post)
    return service


@pytest.fixture(autouse=True)
def webhook_resolver(monkeypatch: pytest.MonkeyPatch) -> FakeResolver:
    """The webhook URL check's name lookup, replaced for every test (#84).

    No test asks a real nameserver. A name is public unless a test lists
    it in ``webhook_resolver.refused_hosts``.
    """
    resolver = FakeResolver()
    monkeypatch.setattr(
        webhook_services, "_public_destination", resolver.public_destination
    )
    return resolver


@pytest.fixture(autouse=True)
def webhook_receiver(monkeypatch: pytest.MonkeyPatch) -> FakeReceiver:
    """Every webhook receiver, replaced for every test (#86, ADR 0136).

    No test sends an event over the network. A request is recorded and
    answered 200 unless a test sets other answers
    (``webhook_receiver.answers``).
    """
    receiver = FakeReceiver()
    monkeypatch.setattr(webhook_delivery, "_post", receiver.post)
    return receiver


@pytest.fixture(autouse=True)
def client_document_host(monkeypatch: pytest.MonkeyPatch) -> FakeDocumentHost:
    """Every host of a client ID metadata document, replaced for every test
    (#943). No test reads one over the network. An address answers only what
    a test publishes there (``client_document_host.publish``).
    """
    host = FakeDocumentHost()
    monkeypatch.setattr(client_documents, "_get", host.get)
    return host


@pytest.fixture(autouse=True)
def _force_login_passes_mfa(monkeypatch: pytest.MonkeyPatch) -> None:
    """``Client.force_login`` as a whole login: the session's lifetime
    clocks start (#100), and for an Account with MFA it passed MFA."""
    original = Client.force_login

    def force_login(self: Client, user: Any, backend: str | None = None) -> None:
        original(self, user, backend)
        session = self.session
        start_lifetime(session)
        session.save()
        if has_mfa(user):
            pass_mfa(self.session, user)

    monkeypatch.setattr(Client, "force_login", force_login)
