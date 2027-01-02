"""An AI assistant allowed while a password change runs keeps nothing once
the change commits (issue #944, ADR 0191).

The Account has nothing from any assistant when the change begins. Another
session of the Account then asks for an assistant and allows it, after the
ending ran and before the change commits. It runs on a connection of its
own. Made-up data only.
"""

from collections.abc import Callable, Iterator
from typing import Any

import pytest

from apps.accounts.tests.headless import (
    BROWSER,
    NEW_PASSWORD,
    PASSWORD,
    HeadlessSession,
)
from apps.accounts.tests.social_overlap import remove_audit_rows, verified_player
from apps.accounts.tests.test_fix_admin_set_password_lock_order import (
    Staff,
    staff,  # noqa: F401 - a fixture
)
from apps.partners import linked_apps
from apps.partners.models import LinkConsent
from apps.partners.tests.assistant_flow import SCOPE, Grant, live_tokens
from apps.partners.tests.factories import assistant_application
from apps.partners.tests.linking_flow import (
    approve,
    authorize_url,
    consent_handle,
    signed_in,
)
from apps.partners.tests.test_assistant_access_races import Other, _run_inside
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db(transaction=True)

# Long enough for both requests when nothing makes them wait.
HEAD_START = 3.0


@pytest.fixture(autouse=True)
def _audit_rows_removed(transactional_db: None) -> Iterator[None]:
    yield
    remove_audit_rows()


def _allow_during(
    monkeypatch: pytest.MonkeyPatch, account: Any, change: Callable[[], int]
) -> None:
    """Run ``change``, and allow an assistant between its ending and its
    commit. Nothing of the assistant may be left."""
    PlayerFactory.create(account=account)
    application = assistant_application()
    browser = signed_in(account)

    def allow() -> int:
        page = browser.get(authorize_url(application, scope=SCOPE))
        return int(approve(browser, consent_handle(page)).status_code)

    other = Other(allow)

    def start() -> None:
        other.thread.start()
        other.thread.join(HEAD_START)

    _run_inside(monkeypatch, linked_apps, "end_assistant_access", start)

    assert change() in (200, 302)
    answer = other.finish()

    assert not Grant.objects.exists()
    assert not LinkConsent.objects.exists()
    assert live_tokens(application) == 0
    assert answer == 401


def test_an_assistant_allowed_during_a_password_change_keeps_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account = verified_player()
    session = HeadlessSession(BROWSER)
    assert session.login(account.email).status_code == 200

    def change() -> int:
        sent = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
        return int(session.post("account/password/change", sent).status_code)

    _allow_during(monkeypatch, account, change)


def test_an_assistant_allowed_while_staff_set_a_password_keeps_nothing(
    monkeypatch: pytest.MonkeyPatch,
    staff: Staff,  # noqa: F811 - the fixture
) -> None:
    _allow_during(monkeypatch, staff.target, staff.set_password)
