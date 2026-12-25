"""Verifying in the signup session removes its plain-text hold (#476 review).

When verification makes the Player from the stored row, the session's
copy of the details (``open_signup_details``, plain text) must not
outlive the Player. Made-up data only.
"""

from collections.abc import Iterator

import pytest
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.backends.db import SessionStore
from django.core.cache import cache

from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    VERIFY_PREFIX,
    HeadlessSession,
    key_from_link,
    link_in_last_mail,
)
from apps.players.models import Player
from apps.players.signup import SIGNUP_DETAILS_SESSION_KEY

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("commit_after_each_request"),
]


@pytest.fixture(autouse=True)
def _clear_rate_limits() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _session(session: HeadlessSession) -> SessionBase:
    if session.base == APP:
        assert session.token
        return SessionStore(session_key=session.token)
    return session.client.session


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_verifying_in_the_signup_session_drops_its_hold(base: str) -> None:
    session = HeadlessSession(base)
    assert session.signup().status_code == 401
    assert SIGNUP_DETAILS_SESSION_KEY in _session(session)
    key = key_from_link(link_in_last_mail(VERIFY_PREFIX), VERIFY_PREFIX)

    session.post("auth/email/verify", {"key": key})

    assert Player.objects.count() == 1
    assert SIGNUP_DETAILS_SESSION_KEY not in _session(session)
