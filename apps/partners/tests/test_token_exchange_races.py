"""A token exchange at the same moment as something that ends the player's
token (issue #945, ADR 0189), both ways round, in real transactions.

- The other side commits first: the exchange waits for it on a lock (seen in
  ``pg_stat_activity``) and then gives nothing.
- The exchange commits first: the other side waits, and then the API token
  works nowhere.

Audit Events are append-only, so none is stored: the flush after a test that
commits could not remove one. Made-up data only.
"""

import threading
import time
from collections.abc import Callable
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from django.db import connection, transaction
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.accounts.sign_in_methods import SignInMethodChange, report_sign_in_change
from apps.accounts.social_adapter import lock_account
from apps.accounts.tests.factories import enroll_totp
from apps.partners import linked_apps, token_exchange
from apps.partners.approval import revoke_tokens
from apps.partners.linked_apps import revoke_linked_app
from apps.partners.models import (
    AssistantApiToken,
    McpServerSecret,
    PartnerApplication,
)
from apps.partners.oauth import _stored
from apps.partners.tests.assistant_flow import REVOKE_URL, post, refresh, stored_tokens
from apps.partners.tests.exchange_flow import (
    RefreshToken,
    player_account,
)
from apps.partners.tests.factories import assistant_application
from apps.partners.token_exchange import (
    BadPlayerToken,
    BadServerSecret,
    Exchanged,
    exchange,
    find_api_token,
    live_secret,
    revoke_secrets,
    rotate_secret,
)

pytestmark = pytest.mark.django_db(transaction=True)

TIMEOUT = 15.0


@pytest.fixture(autouse=True)
def no_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    store = SimpleNamespace(objects=SimpleNamespace(create=lambda **kwargs: None))
    monkeypatch.setattr("apps.audit.services.AuditEvent", store)


class World:
    """One player with one assistant, and the MCP server."""

    def __init__(self) -> None:
        self.application: PartnerApplication = assistant_application()
        self.account: Any = player_account()
        self.raw, self.raw_refresh = stored_tokens(
            self.application, account=self.account
        )
        found = live_secret(rotate_secret().raw)
        assert found is not None
        self.secret: McpServerSecret = found

    def exchange(self) -> Exchanged:
        return exchange(self.raw, self.secret, lambda account_id: None)


@pytest.fixture
def world() -> World:
    return World()


def _remove(world: World) -> None:
    revoke_linked_app(world.account, world.application.client_id)


def _suspend(world: World) -> None:
    """As the approval service does: the row ``FOR UPDATE``, then its tokens."""
    with transaction.atomic():
        row = PartnerApplication.objects.select_for_update().get(
            pk=world.application.pk
        )
        row.suspended_at = timezone.now()
        row.save(update_fields=["suspended_at"])
        revoke_tokens(row)


def _delete(world: World) -> None:
    delete_account(world.account, actor=world.account)


def _refresh(world: World) -> None:
    response = refresh(world.application, world.raw_refresh)
    assert response.status_code == 200, response.content


def _revoke_at_the_endpoint(world: World) -> None:
    response = post(world.application, REVOKE_URL, token=world.raw)
    assert response.status_code == 200, response.content


def _revoke_as_staff(world: World) -> None:
    RefreshToken.objects.get(user=world.account).revoke()


def _change_password(world: World) -> None:
    """What a password view does around its signal (#944)."""
    with transaction.atomic():
        lock_account(world.account.pk)
        report_sign_in_change(world.account.pk, SignInMethodChange.PASSWORD_CHANGED)


def _add_first_two_factor(world: World) -> None:
    with transaction.atomic():
        enroll_totp(world.account)
        report_sign_in_change(world.account.pk, SignInMethodChange.TOTP_ADDED)


ENDINGS = [
    _change_password,
    _add_first_two_factor,
    _remove,
    _suspend,
    _delete,
    _refresh,
    _revoke_at_the_endpoint,
    _revoke_as_staff,
]


def _waits_on_a_lock() -> bool:
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        with connection.cursor() as cursor:
            # A transaction otherwise keeps what it read first.
            cursor.execute("SELECT pg_stat_clear_snapshot()")
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() "
                "AND wait_event_type = 'Lock' AND pid <> pg_backend_pid()"
            )
            row = cursor.fetchone()
        if row is not None and row[0] > 0:
            return True
        time.sleep(0.02)
    return False


def _race(first: Callable[[], Any], second: Callable[[], Any]) -> tuple[Any, Any]:
    """Run ``first`` in a transaction that stays open until ``second`` waits
    on a lock. What each returned or raised; fails when nothing waited."""
    started, release = threading.Event(), threading.Event()
    results: dict[str, Any] = {}

    def hold() -> None:
        try:
            with transaction.atomic():
                results["first"] = first()
                started.set()
                release.wait(TIMEOUT)
        except Exception as error:
            results["first"] = error
        finally:
            started.set()
            connection.close()

    def run() -> None:
        try:
            results["second"] = second()
        except Exception as error:
            results["second"] = error
        finally:
            connection.close()

    threads = [threading.Thread(target=hold), threading.Thread(target=run)]
    threads[0].start()
    assert started.wait(TIMEOUT)
    threads[1].start()
    waited = _waits_on_a_lock()
    release.set()
    for thread in threads:
        thread.join(TIMEOUT * 2)
    assert waited
    return results["first"], results["second"]


def _outcome(work: Callable[[], Any]) -> Any:
    """What ``work`` returned or raised, for a thread of its own."""
    try:
        return work()
    except Exception as error:
        return error
    finally:
        connection.close()


def _without_waiting(lock: Callable[[], bool]) -> bool:
    """``lock()``, which fails when it has to wait for another connection."""
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout = '2s'")
    return lock()


@pytest.mark.parametrize("end", ENDINGS)
def test_an_exchange_after_the_end_of_the_token_gives_nothing(
    end: Callable[[World], None], world: World
) -> None:
    ended, exchanged = _race(lambda: end(world), world.exchange)

    assert ended is None
    assert isinstance(exchanged, BadPlayerToken), exchanged
    assert not AssistantApiToken.objects.exists()


@pytest.mark.parametrize("end", ENDINGS)
def test_an_api_token_made_just_before_the_end_is_dead_after_it(
    end: Callable[[World], None], world: World
) -> None:
    exchanged, ended = _race(world.exchange, lambda: end(world))

    assert isinstance(exchanged, Exchanged), exchanged
    assert ended is None
    assert find_api_token(exchanged.access_token) is None


def test_an_exchange_that_waits_holds_nothing_a_sign_in_change_needs(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A password view holds the Account ``FOR NO KEY UPDATE`` before the
    ending asks for it ``FOR UPDATE``. An exchange that comes between waits,
    and the change does not wait for it."""
    lock = linked_apps._lock_account
    results: list[Any] = []
    other = threading.Thread(target=lambda: results.append(_outcome(world.exchange)))

    def exchange_then_lock(account_id: Any) -> bool:
        other.start()
        assert _waits_on_a_lock()
        return _without_waiting(lambda: lock(account_id))

    monkeypatch.setattr(linked_apps, "_lock_account", exchange_then_lock)

    _change_password(world)
    other.join(TIMEOUT)

    assert isinstance(results[0], BadPlayerToken), results


def test_exchanges_that_wait_for_each_other_do_not_hold_the_account(
    world: World,
) -> None:
    """Else a steady stream of them would never let a removal or a change of
    password have it."""
    results: list[Any] = []
    other = threading.Thread(target=lambda: results.append(_outcome(world.exchange)))

    with transaction.atomic():
        world.exchange()
        other.start()
        assert _waits_on_a_lock()
        assert _without_waiting(lambda: linked_apps._lock_account(world.account.pk))
    other.join(TIMEOUT)

    assert isinstance(results[0], Exchanged), results


def test_a_secret_revoked_first_gives_nothing(world: World) -> None:
    """Nothing waits here: the exchange reads the secret again at its end."""
    raised: list[Exception] = []

    def revoke() -> None:
        revoke_secrets()
        connection.close()

    def revoke_meanwhile(application: PartnerApplication) -> Any:
        other = threading.Thread(target=revoke)
        other.start()
        other.join(TIMEOUT)
        return _stored(application)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("apps.partners.token_exchange._stored", revoke_meanwhile)
        try:
            world.exchange()
        except BadServerSecret as error:
            raised.append(error)

    assert len(raised) == 1
    assert not AssistantApiToken.objects.exists()


def test_an_api_token_made_just_before_a_revocation_is_dead(world: World) -> None:
    release, made = threading.Event(), threading.Event()
    results: list[Exchanged] = []

    def hold() -> None:
        with transaction.atomic():
            results.append(world.exchange())
            made.set()
            release.wait(TIMEOUT)
        connection.close()

    thread = threading.Thread(target=hold)
    thread.start()
    assert made.wait(TIMEOUT)
    # It waits for no exchange: in an emergency it has to work at once.
    assert revoke_secrets() == 1
    release.set()
    thread.join(TIMEOUT)

    assert AssistantApiToken.objects.count() == 1
    assert find_api_token(results[0].access_token) is None


def test_two_rotations_at_once_leave_one_current_secret(world: World) -> None:
    first, second = _race(rotate_secret, rotate_secret)

    assert McpServerSecret.objects.filter(ends_at__isnull=True).count() == 1
    # The second came after the first, whose secret is now the one before.
    assert live_secret(second.raw) is not None
    assert live_secret(first.raw) is not None
    secret = McpServerSecret.objects.get(pk=world.secret.pk)
    newest = McpServerSecret.objects.order_by("-pk")[0]
    assert secret.ends_at is not None
    assert secret.ends_at <= newest.created_at


def test_two_first_rotations_at_once_leave_one_current_secret() -> None:
    first, second = _race(rotate_secret, rotate_secret)

    assert live_secret(first.raw) is not None
    assert live_secret(second.raw) is not None
    assert McpServerSecret.objects.filter(ends_at__isnull=True).count() == 1


def test_the_cleanup_waits_for_nobody(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.exchange()
    past = timezone.now() - timedelta(minutes=5)
    AssistantApiToken.objects.update(
        created_at=past, expires_at=past + timedelta(seconds=60)
    )
    locked, release = threading.Event(), threading.Event()

    def hold() -> None:
        with transaction.atomic():
            list(AssistantApiToken.objects.select_for_update())
            locked.set()
            release.wait(TIMEOUT)
        connection.close()

    thread = threading.Thread(target=hold)
    thread.start()
    assert locked.wait(TIMEOUT)
    with connection.cursor() as cursor:
        cursor.execute("SET lock_timeout = '2s'")
    try:
        token_exchange.delete_expired_api_tokens()
        assert AssistantApiToken.objects.count() == 1
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET lock_timeout")
        release.set()
        thread.join(TIMEOUT)

    token_exchange.delete_expired_api_tokens()
    assert AssistantApiToken.objects.count() == 0
