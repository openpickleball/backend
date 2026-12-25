"""A request whose session ended while it waited leaves the cookie alone
(issue #833).

Ending a session from the list may wait for the same browser's password
change, which gives that browser a new session. The waiting request then
answers signed out, for the old session. Its answer also deleted the
session cookie, so the browser lost the new session. Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.conf import settings as django_settings

from apps.accounts import session_views
from apps.accounts.sessions import end_other_sessions
from apps.accounts.tests.headless import NEW_PASSWORD, PASSWORD
from apps.accounts.tests.social_overlap import (
    OtherRequest,
    is_signed_in,
    other_session_id,
    remove_audit_rows,
    same_browser,
    signed_in,
    verified_player,
)
from apps.audit.models import AuditAction, AuditEvent

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def _audit_rows_removed(transactional_db: None) -> Iterator[None]:
    yield
    remove_audit_rows()


def test_a_password_change_in_the_same_browser_keeps_it_signed_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    verified_player()
    browser = signed_in()
    signed_in()
    sent = {"sessions": [other_session_id(browser)]}
    other_tab = same_browser(browser)
    end = OtherRequest(lambda: other_tab.delete_json("auth/sessions", sent))

    def let_the_end_wait_then_end_sessions(*args: Any) -> None:
        # The change holds the Account, and has not committed.
        end.run()
        end_other_sessions(*args)

    monkeypatch.setattr(
        session_views, "end_other_sessions", let_the_end_wait_then_end_sessions
    )

    changed = browser.post(
        "account/password/change",
        {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )

    assert changed.status_code == 200, changed.content
    answer: Any = end.result()
    assert end.waited
    assert answer.status_code == 401, answer.content
    # Neither set nor deleted: the browser's cookie is the new session's.
    assert django_settings.SESSION_COOKIE_NAME not in answer.cookies
    assert is_signed_in(browser)
    events = AuditEvent.objects.filter(action=AuditAction.SESSION_END)
    assert not events.exists()
