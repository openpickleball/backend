"""A timed refresh of an Operations page never moves "last seen" (#806,
ADR 0165, OD27). Made-up data only."""

import time
from typing import Any

import pytest
from django.conf import settings
from django.contrib.sessions.models import Session
from django.test import Client
from django.urls import reverse

from apps.accounts.sessions import (
    SESSION_SEEN_KEY,
    SESSION_SHORT_KEY,
    SESSION_STARTED_KEY,
)
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory

pytestmark = pytest.mark.django_db

DAY = 86400
REFRESH = {"X-Operations-Refresh": "true"}


@pytest.fixture
def account() -> Any:
    return UserFactory.create(is_staff=True)


@pytest.fixture
def staff_client(client: Client, account: Any) -> Client:
    client.force_login(account)
    return client


def _age(client: Client, *, started: int, seen: int) -> None:
    session = client.session
    now = int(time.time())
    session[SESSION_STARTED_KEY] = now - started
    session[SESSION_SEEN_KEY] = now - seen
    session.save()


def _stored(client: Client) -> tuple[str, Any]:
    row = Session.objects.get(session_key=client.session.session_key)
    return row.session_data, row.expire_date


@pytest.mark.parametrize("method", ["get", "head"])
def test_od27_a_refresh_leaves_the_session_as_it_was(
    staff_client: Client, method: str
) -> None:
    _age(staff_client, started=7300, seen=7200)
    before = _stored(staff_client)

    response = getattr(staff_client, method)(
        reverse("admin:operations"), headers=REFRESH
    )

    assert response.status_code == 200
    assert _stored(staff_client) == before
    assert settings.SESSION_COOKIE_NAME not in response.cookies


@pytest.mark.parametrize(
    ("path", "method", "headers"),
    [
        ("admin:operations", "get", {}),
        ("admin:operations", "get", {"X-Operations-Refresh": "yes"}),
        ("admin:operations", "post", REFRESH),
        # The header means nothing anywhere else.
        ("admin:index", "get", REFRESH),
    ],
)
def test_od27_any_other_request_moves_last_seen(
    staff_client: Client, path: str, method: str, headers: dict[str, str]
) -> None:
    _age(staff_client, started=7300, seen=7200)

    getattr(staff_client, method)(reverse(path), headers=headers)

    assert time.time() - staff_client.session[SESSION_SEEN_KEY] < 60


@pytest.mark.parametrize(("started", "seen"), [(31 * DAY, 60), (8 * DAY, 7 * DAY + 60)])
def test_od27_an_ended_session_still_ends(
    staff_client: Client, started: int, seen: int
) -> None:
    _age(staff_client, started=started, seen=seen)
    key = staff_client.session.session_key

    response = staff_client.get(reverse("admin:operations"), headers=REFRESH)

    assert response.status_code == 302
    assert not Session.objects.filter(session_key=key).exists()


def test_a_membership_gained_since_still_ends_the_session(
    staff_client: Client, account: Any
) -> None:
    """The shorter lifetime (#232) applies to a refresh too."""
    _age(staff_client, started=3 * DAY, seen=2 * DAY)
    assert staff_client.session[SESSION_SHORT_KEY] is False
    OrganizerMemberFactory.create(account=account)

    response = staff_client.get(reverse("admin:operations"), headers=REFRESH)

    assert response.status_code == 302
