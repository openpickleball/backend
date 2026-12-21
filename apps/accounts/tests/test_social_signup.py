"""Provider signup (#176, ADR 0151): a new player who comes from a
provider finishes OPEN's own signup, with the age screen, the signup
details, and the agreements, and gets a Player without entering their
details twice. Made-up data only.
"""

import json
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialToken
from django.core import mail
from django.test import Client

from apps.accounts.agreements import current_versions
from apps.accounts.models import AgreementAcceptance
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import (
    BROWSER,
    SIGNUP_DETAILS,
    SIGNUP_FULL_NAME,
    SIGNUP_NAMES,
    HeadlessSession,
    verify_from_last_mail,
)
from apps.accounts.tests.social import (
    PROVIDER_FIRST_NAME,
    PROVIDER_LAST_NAME,
    PROVIDER_UID,
    pending_flow,
    provider_login,
)
from apps.audit.models import AuditAction, AuditEvent
from apps.players.models import Player, SignupHold
from apps.players.signup import SIGNUP_DETAILS_SESSION_KEY

pytestmark = pytest.mark.django_db

EMAIL = "provider.signup@example.org"
OTHER_EMAIL = "typed.instead@example.org"
UNDER_13 = {"birth_year": 2025, "birth_month": 1}


def _pending(email: str = EMAIL, *, verified: bool = True) -> HeadlessSession:
    session = HeadlessSession(BROWSER)
    response = provider_login(session, email=email, verified=verified)
    assert response.status_code == 302
    flow = pending_flow(session)
    assert flow is not None
    assert flow["id"] == "provider_signup"
    return session


def _signup(session: HeadlessSession, email: object = EMAIL, **fields: Any) -> Any:
    data: dict[str, Any] = {"email": email, **SIGNUP_DETAILS, **fields}
    return session.post(
        "auth/provider/signup", {k: v for k, v in data.items() if v is not ...}
    )


def _account(email: str = EMAIL) -> Any:
    return UserFactory._meta.model.objects.get(email=email)


def test_a_verified_signup_signs_in_and_makes_the_player() -> None:
    session = _pending()
    mail.outbox.clear()

    response = _signup(session)

    assert response.status_code == 200, response.json()
    assert response.json()["meta"]["is_authenticated"] is True
    account = _account()
    assert not account.has_usable_password()
    player = Player.objects.get(account=account)
    assert player.first_name == SIGNUP_NAMES["first_name"]
    assert player.last_name == SIGNUP_NAMES["last_name"]
    assert player.display_name == SIGNUP_FULL_NAME
    assert not SignupHold.objects.filter(account_id=account.pk).exists()
    assert SIGNUP_DETAILS_SESSION_KEY not in session.client.session
    assert mail.outbox == []
    rows = list(EmailAddress.objects.filter(user=account).values("email", "verified"))
    assert rows == [{"email": EMAIL, "verified": True}]
    accepted = dict(
        AgreementAcceptance.objects.filter(account=account).values_list(
            "agreement", "version"
        )
    )
    assert accepted == dict(current_versions())
    social = SocialAccount.objects.get(user=account)
    assert social.provider == "dummy"
    assert social.uid == str(PROVIDER_UID)
    assert social.extra_data == {}
    assert not SocialToken.objects.exists()


def test_the_signup_records_one_audit_event_with_the_provider_only() -> None:
    session = _pending()

    _signup(session)

    account = _account()
    event = AuditEvent.objects.get(action=AuditAction.SOCIAL_SIGNUP)
    assert event.actor_user_id == account.pk
    assert event.target_object_id == str(account.pk)
    assert event.after == {"provider": "dummy"}
    text = json.dumps([event.before, event.after, event.reason])
    assert str(PROVIDER_UID) not in text
    assert EMAIL not in text


def test_no_player_field_comes_from_the_provider() -> None:
    session = _pending()

    _signup(session)

    player = Player.objects.get(account=_account())
    values = json.dumps(
        [player.first_name, player.last_name, player.display_name, player.city]
    )
    assert PROVIDER_FIRST_NAME not in values
    assert PROVIDER_LAST_NAME not in values


def test_an_unverified_address_is_verified_by_email_first() -> None:
    session = _pending(verified=False)
    mail.outbox.clear()

    response = _signup(session)

    assert response.status_code == 401
    flows = {flow["id"]: flow for flow in response.json()["data"]["flows"]}
    assert flows["verify_email"]["is_pending"] is True
    account = _account()
    assert not Player.objects.filter(account=account).exists()
    rows = list(EmailAddress.objects.filter(user=account).values("email", "verified"))
    assert rows == [{"email": EMAIL, "verified": False}]
    assert len(mail.outbox) == 1

    verified = verify_from_last_mail(session.client, BROWSER, **session._headers())

    # allauth's answer to a verification: signed in or not, the address
    # is verified and the Player is made in its transaction.
    assert verified.status_code in (200, 401), verified.json()
    assert EmailAddress.objects.get(user=account).verified is True
    assert Player.objects.get(account=account).display_name == SIGNUP_FULL_NAME


def test_a_typed_address_is_the_only_one_kept_and_is_unverified() -> None:
    session = _pending(verified=True)
    mail.outbox.clear()

    response = _signup(session, email=OTHER_EMAIL)

    assert response.status_code == 401
    account = _account(OTHER_EMAIL)
    rows = list(EmailAddress.objects.filter(user=account).values("email", "verified"))
    assert rows == [{"email": OTHER_EMAIL, "verified": False}]
    assert not EmailAddress.objects.filter(email=EMAIL).exists()
    assert not Player.objects.filter(account=account).exists()
    assert [message.to for message in mail.outbox] == [[OTHER_EMAIL]]


def test_under_13_is_refused_and_flags_the_session() -> None:
    session = _pending()
    mail.outbox.clear()

    response = _signup(session, **UNDER_13)

    assert response.status_code == 400
    assert response.json()["errors"][0]["code"] == "signup_refused"
    assert not UserFactory._meta.model.objects.exists()
    assert "socialaccount_sociallogin" not in session.client.session
    assert mail.outbox == []
    assert not AuditEvent.objects.exists()

    # A later provider signup in the session gets the same refusal.
    provider_login(session, email=EMAIL, verified=True)
    again = _signup(session)
    assert again.status_code == 400
    assert again.json()["errors"][0]["code"] == "signup_refused"
    assert not UserFactory._meta.model.objects.exists()

    # And so does an email signup.
    assert session.signup().json()["errors"][0]["code"] == "signup_refused"


@pytest.mark.parametrize("missing", ["accepted_terms", "accepted_privacy"])
def test_the_agreements_are_required(missing: str) -> None:
    session = _pending()

    response = _signup(session, **{missing: ...})

    assert response.status_code == 400
    assert [error["param"] for error in response.json()["errors"]] == [missing]
    assert not UserFactory._meta.model.objects.exists()


@pytest.mark.parametrize("missing", ["birth_year", "first_name", "gender_division"])
def test_the_signup_details_are_required(missing: str) -> None:
    session = _pending()

    response = _signup(session, **{missing: ...})

    assert response.status_code == 400
    assert missing in [error["param"] for error in response.json()["errors"]]
    assert not UserFactory._meta.model.objects.exists()
    # The pending signup stays, so the player can correct the form.
    assert "socialaccount_sociallogin" in session.client.session


def test_a_taken_address_answers_like_a_new_unverified_signup() -> None:
    owner = UserFactory.create(email=EMAIL)
    session = _pending(verified=True)
    mail.outbox.clear()

    taken = _signup(session)

    assert taken.status_code == 401
    flows = {flow["id"]: flow for flow in taken.json()["data"]["flows"]}
    assert flows["verify_email"]["is_pending"] is True
    assert "email_taken" not in json.dumps(taken.json())
    assert [message.to for message in mail.outbox] == [[EMAIL]]
    assert UserFactory._meta.model.objects.count() == 1
    assert not SocialAccount.objects.exists()
    assert not SignupHold.objects.exists()
    assert not AgreementAcceptance.objects.exclude(account=owner).exists()
    assert not AuditEvent.objects.filter(action=AuditAction.SOCIAL_SIGNUP).exists()

    # The same answer as a new address that is not verified.
    fresh = _pending("fresh.player@example.org", verified=False)
    new = _signup(fresh, email="fresh.player@example.org")
    assert new.status_code == taken.status_code
    assert sorted(new.json()["data"]) == sorted(taken.json()["data"])


def test_an_address_another_account_only_added_is_not_taken() -> None:
    other = UserFactory.create(email="other.player@example.org")
    EmailAddress.objects.create(user=other, email=EMAIL, primary=False, verified=False)
    session = _pending(verified=True)

    response = _signup(session)

    assert response.status_code == 200, response.json()
    account = _account()
    assert EmailAddress.objects.get(user=account).verified is True


def test_signup_without_a_pending_provider_login_is_a_conflict() -> None:
    session = HeadlessSession(BROWSER)

    response = _signup(session)

    assert response.status_code == 409


def test_a_signed_in_session_cannot_sign_up_again() -> None:
    session = _pending()
    account = UserFactory.create(email="signed.in@example.org")
    session.client.force_login(account)

    response = _signup(session)

    assert response.status_code == 409
    assert not UserFactory._meta.model.objects.filter(email=EMAIL).exists()


def test_each_provider_signup_counts_once_against_the_signup_limit(
    settings: Any,
) -> None:
    settings.ACCOUNT_RATE_LIMITS = {**settings.ACCOUNT_RATE_LIMITS, "signup": "2/m/ip"}
    session = _pending()

    first = _signup(session, birth_year=...)
    second = _signup(session, birth_year=...)
    third = _signup(session, birth_year=...)

    assert [first.status_code, second.status_code, third.status_code] == [
        400,
        400,
        429,
    ]


def test_the_app_client_has_no_provider_signup() -> None:
    response = Client().post(
        "/_allauth/app/v1/auth/provider/signup",
        {"email": EMAIL, **SIGNUP_DETAILS},
        content_type="application/json",
    )

    assert response.status_code == 404
