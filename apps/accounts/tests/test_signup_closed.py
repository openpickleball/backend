"""The signup switch closes sign-up on both clients (#68, ADR 0122).

With ``SIGNUP_OPEN`` false, sign-up and its two checks answer allauth's
403 and write nothing, and allauth's config reports signup closed.
Login, password reset, and verifying an address from an earlier
sign-up keep working. Made-up addresses on example.org only.
"""

from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client
from pytest_django.fixtures import Settings

from apps.accounts.models import AgreementAcceptance
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    PASSWORD,
    HeadlessSession,
    signup,
    verify_from_last_mail,
)
from apps.players.models import Player, SignupHold

pytestmark = pytest.mark.django_db

CLIENTS = [APP, BROWSER]
NEW_EMAIL = "closed.signup@example.org"
EXISTING_EMAIL = "existing.player@example.org"


@pytest.fixture
def closed(settings: Settings) -> None:
    settings.SIGNUP_OPEN = False


@pytest.fixture
def existing() -> Any:
    account = UserFactory.create(email=EXISTING_EMAIL, password=PASSWORD)
    EmailAddress.objects.create(
        user=account, email=EXISTING_EMAIL, primary=True, verified=True
    )
    return account


@pytest.mark.parametrize("base", CLIENTS)
def test_config_reports_signup_closed(closed: None, base: str) -> None:
    response = HeadlessSession(base).get("config")

    assert response.status_code == 200
    assert response.json()["data"]["account"]["is_open_for_signup"] is False


@pytest.mark.parametrize("base", CLIENTS)
def test_config_reports_signup_open(settings: Settings, base: str) -> None:
    settings.SIGNUP_OPEN = True

    response = HeadlessSession(base).get("config")

    assert response.json()["data"]["account"]["is_open_for_signup"] is True


@pytest.mark.parametrize("base", CLIENTS)
def test_signup_gets_403_and_writes_nothing(closed: None, base: str) -> None:
    accounts = get_user_model().objects.count()

    response = HeadlessSession(base).signup(NEW_EMAIL)

    assert response.status_code == 403
    assert get_user_model().objects.count() == accounts
    assert not EmailAddress.objects.filter(email=NEW_EMAIL).exists()
    assert not SignupHold.objects.exists()
    assert not AgreementAcceptance.objects.exists()
    assert mail.outbox == []


@pytest.mark.parametrize("base", CLIENTS)
def test_signup_for_a_taken_address_gets_the_same_403(
    closed: None, existing: Any, base: str
) -> None:
    response = HeadlessSession(base).signup(EXISTING_EMAIL)

    assert response.status_code == 403
    assert mail.outbox == []


@pytest.mark.parametrize("base", CLIENTS)
def test_age_check_gets_403(closed: None, base: str) -> None:
    assert HeadlessSession(base).age_check().status_code == 403


@pytest.mark.parametrize("base", CLIENTS)
def test_password_check_gets_403(closed: None, base: str) -> None:
    assert HeadlessSession(base).password_check().status_code == 403


@pytest.mark.parametrize("base", CLIENTS)
def test_login_still_works(closed: None, existing: Any, base: str) -> None:
    response = HeadlessSession(base).login(EXISTING_EMAIL)

    assert response.status_code == 200
    assert response.json()["meta"]["is_authenticated"] is True


@pytest.mark.parametrize("base", CLIENTS)
def test_password_reset_request_still_mails(
    closed: None, existing: Any, base: str
) -> None:
    response = HeadlessSession(base).post(
        "auth/password/request", {"email": EXISTING_EMAIL}
    )

    assert response.status_code == 200
    assert [message.to for message in mail.outbox] == [[EXISTING_EMAIL]]


def test_an_earlier_signup_still_verifies(settings: Settings) -> None:
    settings.SIGNUP_OPEN = True
    assert signup(Client(), APP, NEW_EMAIL).status_code == 401
    settings.SIGNUP_OPEN = False

    verify_from_last_mail(Client(), APP)

    assert EmailAddress.objects.get(email=NEW_EMAIL).verified
    account = get_user_model().objects.get_by_natural_key(NEW_EMAIL)
    assert Player.objects.filter(account=account).exists()
    assert HeadlessSession(APP).login(NEW_EMAIL).status_code == 200
