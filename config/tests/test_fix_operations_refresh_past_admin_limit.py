"""A timed refresh past the admin limit moved "last seen" (#806, OD27).

The admin answered with a redirect to its login page. A browser follows it
and keeps the refresh header, but the login page is an ordinary page, so
the session looked used. Made-up data only.
"""

import time
from typing import Any

import pytest
from django.contrib.sessions.models import Session
from django.test import Client
from django.urls import reverse

from apps.accounts.sessions import SESSION_SEEN_KEY, SESSION_STARTED_KEY
from apps.accounts.tests.admin import age_mfa_steps
from apps.accounts.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

REFRESH = {"HX-Request": "true", "X-Operations-Refresh": "true"}
PAGES = ("admin:operations", "tasks")


def _url(name: str) -> str:
    if name == "admin:operations":
        return reverse(name)
    return reverse("admin:operations_tab", args=[name])


@pytest.mark.parametrize("name", PAGES)
def test_a_refresh_past_the_admin_limit_leaves_the_session_as_it_was(
    client: Client, settings: Any, name: str
) -> None:
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))
    age_mfa_steps(client.session, settings.ADMIN_SESSION_SECONDS + 5)
    session = client.session
    session[SESSION_STARTED_KEY] = int(time.time()) - 7300
    session[SESSION_SEEN_KEY] = int(time.time()) - 7200
    session.save()
    key = session.session_key
    before = Session.objects.values_list("session_data", "expire_date").get(pk=key)

    # As the browser does: it follows a redirect and sends the header again.
    response = client.get(_url(name), headers=REFRESH, follow=True)

    after = Session.objects.values_list("session_data", "expire_date").get(pk=key)
    assert after == before
    assert response.redirect_chain == []
    assert response.status_code == 403
    assert "no-store" in response["Cache-Control"]


@pytest.mark.parametrize("name", PAGES)
def test_a_refresh_without_a_session_is_refused(client: Client, name: str) -> None:
    response = client.get(_url(name), headers=REFRESH)

    assert response.status_code == 403
