"""A signed-out connect never reaches the provider (#176, ADR 0151).

Only a signed-in session connects a provider account, so a signed-out
``process=connect`` goes back to the web app with the error the callback
would give (``permission_denied``) before any provider redirect. Made-up
data only.
"""

from urllib.parse import parse_qs, urlsplit

import pytest

from apps.accounts.tests.headless import BROWSER, HeadlessSession
from apps.accounts.tests.social import CALLBACK_URL, redirect_to_provider

pytestmark = pytest.mark.django_db


def test_a_signed_out_connect_is_refused_before_the_provider() -> None:
    session = HeadlessSession(BROWSER)

    response = redirect_to_provider(session, process="connect")

    assert response.status_code == 302
    location = urlsplit(response["Location"])
    assert location.path == CALLBACK_URL
    query = parse_qs(location.query)
    assert query["error"] == ["permission_denied"]
    assert query["error_process"] == ["connect"]
    assert "socialaccount_states" not in session.client.session
