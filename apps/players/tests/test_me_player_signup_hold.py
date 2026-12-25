"""The Player create endpoint reads the stored signup hold first (#476).

``POST /api/v1/me/player`` takes its values from the ``SignupHold`` row
when the body sends no profile field (a body with one replaces the row),
else from the session hold, then the body, and deletes the row once the
Player exists or the Account already has one. Made-up data only.
"""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError

from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    SESSION_EMAIL,
    SIGNUP_FULL_NAME,
    VERIFY_PREFIX,
    HeadlessSession,
    csrf_header,
    key_from_link,
    link_in_last_mail,
)
from apps.players import signup as signup_module
from apps.players.models import Player, SignupHold
from apps.players.signup import SignupDetails, store_signup_hold
from apps.players.tests.factories import PlayerFactory

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("commit_after_each_request"),
]

ME_PLAYER = "/api/v1/me/player"
BODY = {
    "first_name": "Bodyname",
    "last_name": "Bodysurname",
    "birth_year": 1980,
    "birth_month": 2,
    "gender_division": "mens",
}


@pytest.fixture(autouse=True)
def _clear_rate_limits() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _refuse(**kwargs: object) -> Player:
    raise ValidationError({"first_name": ["Made-up refusal."]})


def _create(session: HeadlessSession, data: dict[str, Any]) -> Any:
    if session.base == BROWSER:
        headers = csrf_header(session.client)
    else:
        headers = {"X-Session-Token": session.token or ""}
    return session.client.post(
        ME_PLAYER, json.dumps(data), content_type="application/json", headers=headers
    )


def _signup_with_failed_create(
    base: str, monkeypatch: pytest.MonkeyPatch
) -> HeadlessSession:
    """Sign up and verify while the Player create on verification fails."""
    session = HeadlessSession(base)
    assert session.signup().status_code == 401
    key = key_from_link(link_in_last_mail(VERIFY_PREFIX), VERIFY_PREFIX)
    with monkeypatch.context() as patch:
        patch.setattr(signup_module, "create_player", _refuse)
        HeadlessSession(base).post("auth/email/verify", {"key": key})
    assert not Player.objects.exists()
    assert SignupHold.objects.exists()
    return session


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_fresh_session_creates_the_player_from_the_row(
    base: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signup_with_failed_create(base, monkeypatch)
    fresh = HeadlessSession(base)
    assert fresh.login(SESSION_EMAIL).status_code == 200

    response = _create(fresh, {})

    assert response.status_code == 201, response.json()
    assert response.json()["display_name"] == SIGNUP_FULL_NAME
    assert not SignupHold.objects.exists()


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_the_row_wins_over_the_session_hold(
    base: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _signup_with_failed_create(base, monkeypatch)
    hold = SignupHold.objects.get()
    hold.first_name = "Rowname"
    hold.save()
    assert session.login(SESSION_EMAIL).status_code == 200

    response = _create(session, {})

    assert response.status_code == 201, response.json()
    player = Player.objects.get()
    assert player.first_name == "Rowname"
    assert not SignupHold.objects.exists()


def _verify(account: Any) -> None:
    EmailAddress.objects.create(
        user=account, email=account.email, primary=True, verified=True
    )


def test_a_create_for_an_existing_player_deletes_the_row() -> None:
    player = PlayerFactory.create()
    account = player.account
    _verify(account)
    store_signup_hold(
        account,
        SignupDetails(
            birth_year=1985,
            birth_month=3,
            gender_division="mens",
            first_name="Made",
            last_name="Upname",
            city="",
            region="",
        ),
    )
    client = HeadlessSession(APP).client
    client.force_login(account)

    response = client.post(ME_PLAYER, {}, content_type="application/json")

    assert response.status_code == 200
    assert not SignupHold.objects.filter(account=account).exists()


def test_without_a_row_or_a_session_hold_the_body_is_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _signup_with_failed_create(APP, monkeypatch)
    SignupHold.objects.all().delete()
    fresh = HeadlessSession(APP)
    assert fresh.login(SESSION_EMAIL).status_code == 200

    response = _create(fresh, BODY)

    assert response.status_code == 201, response.json()
    assert Player.objects.get().first_name == "Bodyname"


def test_another_accounts_row_is_never_read() -> None:
    other = UserFactory.create()
    store_signup_hold(
        other,
        SignupDetails(
            birth_year=1985,
            birth_month=3,
            gender_division="mens",
            first_name="Otherrow",
            last_name="Upname",
            city="",
            region="",
        ),
    )
    account = UserFactory.create()
    _verify(account)
    client = HeadlessSession(APP).client
    client.force_login(account)

    response = client.post(ME_PLAYER, BODY, content_type="application/json")

    assert response.status_code == 201, response.json()
    assert Player.objects.get(account=account).first_name == "Bodyname"
    assert SignupHold.objects.filter(account=other).exists()
    assert get_user_model().objects.count() == 2
