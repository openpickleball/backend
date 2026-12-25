"""A change of login email needs a recent reauthentication (#427).

Adding an address (which, with ACCOUNT_CHANGE_EMAIL, starts a change of
login), marking one as primary, and removing one all need allauth's
reauthentication within ACCOUNT_REAUTHENTICATION_TIMEOUT, on both
headless clients. Without it allauth answers its 401 with the
``reauthenticate`` flow and changes nothing. A login alone does not count.
Made-up data only.
"""

from typing import Any

import pytest
from allauth.account import app_settings as account_settings
from allauth.account.internal.flows.login import AUTHENTICATION_METHODS_SESSION_KEY
from allauth.account.models import EmailAddress
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import Client

from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    HeadlessSession,
    signup,
    verify_from_last_mail,
)

pytestmark = pytest.mark.django_db

OLD = "reauth.old@example.org"
NEW = "reauth.new@example.org"
OTHER = "reauth.other@example.org"
CLIENTS = pytest.mark.parametrize("base", [APP, BROWSER])


def _verified_account() -> Any:
    """An Account signed up and verified through the headless API."""
    signup(Client(), APP, OLD)
    verify_from_last_mail(Client(), APP)
    mail.outbox.clear()
    cache.clear()
    return get_user_model()._default_manager.get_by_natural_key(OLD)


def _signed_in(base: str) -> HeadlessSession:
    session = HeadlessSession(base)
    assert session.login(OLD).status_code == 200
    return session


def _addresses() -> list[tuple[str, bool, bool]]:
    return sorted(EmailAddress.objects.values_list("email", "primary", "verified"))


def _assert_reauthentication_required(response: Any) -> None:
    assert response.status_code == 401, response.content
    body = response.json()
    assert body["meta"]["is_authenticated"] is True
    assert {"id": "reauthenticate"} in body["data"]["flows"]


def _age_reauthentication(session: HeadlessSession, seconds: float) -> None:
    """Move every authentication record in the session ``seconds`` back."""
    store = session.store()
    records = store[AUTHENTICATION_METHODS_SESSION_KEY]
    for record in records:
        record["at"] -= seconds
    store[AUTHENTICATION_METHODS_SESSION_KEY] = records
    store.save()


def test_settings_require_reauthentication_with_allauths_timeout() -> None:
    assert settings.ACCOUNT_REAUTHENTICATION_REQUIRED is True
    assert account_settings.REAUTHENTICATION_REQUIRED is True
    assert not hasattr(settings, "ACCOUNT_REAUTHENTICATION_TIMEOUT")
    assert account_settings.REAUTHENTICATION_TIMEOUT == 300


@CLIENTS
def test_adding_an_address_after_only_a_login_is_refused(base: str) -> None:
    _verified_account()
    session = _signed_in(base)
    before = _addresses()
    mail.outbox.clear()

    response = session.post("account/email", {"email": NEW})

    _assert_reauthentication_required(response)
    assert _addresses() == before
    assert not EmailAddress.objects.filter(email=NEW).exists()
    assert mail.outbox == []


@CLIENTS
def test_adding_an_address_after_reauthenticating_succeeds(base: str) -> None:
    _verified_account()
    session = _signed_in(base)
    assert session.reauthenticate().status_code == 200
    mail.outbox.clear()

    response = session.post("account/email", {"email": NEW})

    assert response.status_code == 200, response.content
    assert EmailAddress.objects.filter(email=NEW, verified=False).exists()
    assert [message.to for message in mail.outbox] == [[NEW]]


@CLIENTS
def test_a_wrong_password_does_not_reauthenticate(base: str) -> None:
    _verified_account()
    session = _signed_in(base)
    assert session.reauthenticate("not-the-made-up-password").status_code == 400

    _assert_reauthentication_required(session.post("account/email", {"email": NEW}))
    assert not EmailAddress.objects.filter(email=NEW).exists()


@CLIENTS
def test_a_reauthentication_older_than_the_timeout_no_longer_counts(
    base: str,
) -> None:
    _verified_account()
    session = _signed_in(base)
    assert session.reauthenticate().status_code == 200
    _age_reauthentication(session, account_settings.REAUTHENTICATION_TIMEOUT + 1)
    mail.outbox.clear()

    response = session.post("account/email", {"email": NEW})

    _assert_reauthentication_required(response)
    assert not EmailAddress.objects.filter(email=NEW).exists()
    assert mail.outbox == []


@CLIENTS
def test_marking_an_address_primary_without_reauthenticating_is_refused(
    base: str,
) -> None:
    account = _verified_account()
    EmailAddress.objects.create(user=account, email=OTHER, verified=True, primary=False)
    session = _signed_in(base)
    before = _addresses()

    response = session.client.patch(
        f"{base}/account/email",
        {"email": OTHER, "primary": True},
        content_type="application/json",
        headers=session._headers(),
    )

    _assert_reauthentication_required(response)
    assert _addresses() == before
    account.refresh_from_db()
    assert account.email == OLD


@CLIENTS
def test_removing_an_address_without_reauthenticating_is_refused(base: str) -> None:
    account = _verified_account()
    EmailAddress.objects.create(
        user=account, email=OTHER, verified=False, primary=False
    )
    session = _signed_in(base)
    before = _addresses()

    response = session.delete_json("account/email", {"email": OTHER})

    _assert_reauthentication_required(response)
    assert _addresses() == before


@CLIENTS
def test_removing_a_pending_change_needs_a_fresh_reauthentication(
    base: str,
) -> None:
    _verified_account()
    first = _signed_in(base)
    assert first.reauthenticate().status_code == 200
    assert first.post("account/email", {"email": NEW}).status_code == 200
    before = _addresses()

    second = _signed_in(base)
    response = second.delete_json("account/email", {"email": NEW})

    _assert_reauthentication_required(response)
    assert _addresses() == before
