"""An exchange, a refresh, or an approval that overlaps a change ending every
AI assistant's access leaves nothing behind (issue #944, ADR 0191).

Whichever comes first. The change here holds the Account as the password
views do, ``FOR NO KEY UPDATE``, which by itself does not wait for a token
request. Each side runs on its own connection. Made-up data only.
"""

import threading
from collections.abc import Callable
from typing import Any

import pytest
from django.db import connection, transaction
from django.test import Client

from apps.accounts.sign_in_methods import SignInMethodChange, report_sign_in_change
from apps.accounts.social_adapter import lock_account
from apps.accounts.tests.factories import UserFactory
from apps.partners import linked_apps, linking, oauth
from apps.partners.models import LinkConsent, PartnerApplication
from apps.partners.tests.assistant_flow import (
    SCOPE,
    Grant,
    exchange,
    live_tokens,
    refresh,
    stored_code,
    stored_tokens,
)
from apps.partners.tests.factories import assistant_application
from apps.partners.tests.linking_flow import (
    approve,
    authorize_url,
    consent_handle,
    signed_in,
)
from apps.players import services as player_services
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db(transaction=True)

TIMEOUT = 10.0


@pytest.fixture(autouse=True)
def _no_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A committed Audit Event could not be flushed after the test."""
    for module in (linked_apps, linking, player_services):
        monkeypatch.setattr(module, "record_event", lambda **kwargs: None)


class Other:
    """Work on a connection of its own, in a thread."""

    def __init__(self, work: Callable[[], Any]) -> None:
        self.result: Any = None
        self.errors: list[BaseException] = []
        self._work = work
        self.thread = threading.Thread(target=self._run)

    def _run(self) -> None:
        try:
            self.result = self._work()
        except BaseException as error:  # reported by finish()
            self.errors.append(error)
        finally:
            connection.close()

    def start(self, *, waits: bool) -> None:
        """Start it, and check whether it must wait for a lock."""
        self.thread.start()
        self.thread.join(0.7 if waits else TIMEOUT)
        assert self.thread.is_alive() is waits

    def finish(self) -> Any:
        self.thread.join(TIMEOUT * 2)
        assert not self.thread.is_alive()
        assert self.errors == []
        return self.result


def _change_password(account: Any) -> None:
    """What a password view does around its signal."""
    with transaction.atomic():
        lock_account(account.pk)
        report_sign_in_change(account.pk, SignInMethodChange.PASSWORD_CHANGED)


def _token_request(grant: str, application: PartnerApplication, account: Any) -> Any:
    """A ready exchange or refresh."""
    if grant == "code":
        code = stored_code(application, account=account)
        return lambda: exchange(application, *code)
    _, raw = stored_tokens(application, account=account)
    return lambda: refresh(application, raw)


def _run_inside(
    monkeypatch: pytest.MonkeyPatch, module: Any, name: str, act: Callable[[], None]
) -> None:
    """Run ``act`` once, right after the first call of ``module.name``."""
    original = getattr(module, name)
    done: list[bool] = []

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        if not done:
            done.append(True)
            act()
        return result

    monkeypatch.setattr(module, name, wrapped)


@pytest.mark.parametrize("grant", ["code", "refresh"])
def test_a_change_waits_for_a_token_request_and_ends_its_tokens(
    monkeypatch: pytest.MonkeyPatch, grant: str
) -> None:
    """The request holds the Account, so the change starts and waits."""
    account = UserFactory.create()
    application = assistant_application()
    request = _token_request(grant, application, account)
    change = Other(lambda: _change_password(account))
    _run_inside(
        monkeypatch, oauth, "hold_active_account", lambda: change.start(waits=True)
    )

    response = request()
    change.finish()

    assert response.status_code == 200, response.content
    assert live_tokens(application) == 0
    assert refresh(application, response.json()["refresh_token"]).status_code == 400


@pytest.mark.parametrize("grant", ["code", "refresh"])
def test_a_token_request_waits_for_a_change_and_is_refused(
    monkeypatch: pytest.MonkeyPatch, grant: str
) -> None:
    """The change holds the Account, so the request starts and waits."""
    account = UserFactory.create()
    application = assistant_application()
    request = Other(_token_request(grant, application, account))
    _run_inside(
        monkeypatch, linked_apps, "_lock_account", lambda: request.start(waits=True)
    )

    _change_password(account)
    response = request.finish()

    assert response.status_code == 400, response.content
    assert response.json()["error"] == "invalid_grant"
    assert live_tokens(application) == 0


@pytest.mark.parametrize("grant", ["code", "refresh"])
def test_a_token_request_before_the_ending_locks_is_ended(
    monkeypatch: pytest.MonkeyPatch, grant: str
) -> None:
    """It commits after the change began, before the ending holds the Account
    ``FOR UPDATE``: the ending looks only then."""
    account = UserFactory.create()
    application = assistant_application()
    request = Other(_token_request(grant, application, account))
    lock = linked_apps._lock_account

    def request_then_lock(account_id: Any) -> bool:
        request.start(waits=False)
        return lock(account_id)

    monkeypatch.setattr(linked_apps, "_lock_account", request_then_lock)

    _change_password(account)

    assert request.finish().status_code == 200
    assert live_tokens(application) == 0


def _open_consent_page(application: PartnerApplication) -> tuple[Any, Client, str]:
    account = PlayerFactory.create().account
    browser = signed_in(account)
    page = browser.get(authorize_url(application, scope=SCOPE))
    return account, browser, consent_handle(page)


def test_a_change_waits_for_an_approval_and_ends_its_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = assistant_application()
    account, browser, handle = _open_consent_page(application)
    change = Other(lambda: _change_password(account))
    _run_inside(
        monkeypatch, linking, "hold_active_account", lambda: change.start(waits=True)
    )

    assert approve(browser, handle).status_code == 200
    change.finish()

    assert not Grant.objects.exists()
    assert not LinkConsent.objects.exists()


def test_an_approval_waits_for_a_change_and_finds_no_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = assistant_application()
    account, browser, handle = _open_consent_page(application)
    approval = Other(lambda: approve(browser, handle))
    _run_inside(
        monkeypatch, linked_apps, "_lock_account", lambda: approval.start(waits=True)
    )

    _change_password(account)

    assert approval.finish().status_code == 404
    assert not Grant.objects.exists()
    assert not LinkConsent.objects.exists()
