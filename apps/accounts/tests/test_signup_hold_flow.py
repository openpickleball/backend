"""Sign-up details are kept until the Player exists (issue #476, ADR 0094).

Sign-up stores its details in a ``players.SignupHold`` row for the new
Account. Verifying the login address creates the Player from that row, in
any browser or device, so a player never enters the details twice. Made-up
data only.
"""

import logging
from collections.abc import Iterator
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.backends.db import SessionStore
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    NEW_PASSWORD,
    RESET_PREFIX,
    SESSION_EMAIL,
    SIGNUP_FULL_NAME,
    SIGNUP_GENDER_DIVISION,
    SIGNUP_LOCATION,
    SIGNUP_NAMES,
    VERIFY_PREFIX,
    HeadlessSession,
    app_headers,
    csrf_header,
    key_from_link,
    link_in_last_mail,
)
from apps.players import signup as signup_module
from apps.players.models import (
    NameFormat,
    Player,
    PlayerPrivacy,
    SignupHold,
    Visibility,
)
from apps.players.signup import (
    SIGNUP_DETAILS_SESSION_KEY,
    create_player_from_hold,
    stored_signup_details,
)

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
    """The Django session behind a headless client's cookie or token."""
    if session.base == APP:
        assert session.token
        return SessionStore(session_key=session.token)
    return session.client.session


def _account() -> Any:
    return get_user_model().objects.get_by_natural_key(SESSION_EMAIL)


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_signup_stores_one_row_with_the_signup_details(base: str) -> None:
    HeadlessSession(base).signup()

    account = _account()
    assert SignupHold.objects.count() == 1
    details = stored_signup_details(account)
    assert details is not None
    assert (details.first_name, details.last_name) == (
        SIGNUP_NAMES["first_name"],
        SIGNUP_NAMES["last_name"],
    )
    assert (details.birth_year, details.birth_month) == (1990, 6)
    assert details.gender_division == SIGNUP_GENDER_DIVISION
    assert (details.city, details.region) == (
        SIGNUP_LOCATION["city"],
        SIGNUP_LOCATION["region"],
    )


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_taken_address_writes_no_row_and_leaves_the_existing_row(base: str) -> None:
    HeadlessSession(base).signup()
    hold = SignupHold.objects.get()
    before = (hold.pk, hold.created_at, stored_signup_details(hold.account))

    second = HeadlessSession(base)
    response = second.signup(first_name="Other", last_name="Madeupname")

    assert response.status_code == 401
    assert SignupHold.objects.count() == 1
    hold = SignupHold.objects.get()
    assert (hold.pk, hold.created_at, stored_signup_details(hold.account)) == before
    # The session is written as for a new address: held bound to none.
    held = _session(second)[SIGNUP_DETAILS_SESSION_KEY]
    assert held["account"] is None


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_an_under_13_signup_writes_no_row(base: str) -> None:
    response = HeadlessSession(base).signup(birth_year=2024, birth_month=1)

    assert response.status_code == 400
    assert not get_user_model().objects.exists()
    assert not SignupHold.objects.exists()


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_future_age_signup_writes_no_row(base: str) -> None:
    response = HeadlessSession(base).signup(birth_year=2999, birth_month=1)

    assert response.status_code == 400
    assert not SignupHold.objects.exists()


def _verify_key() -> str:
    return key_from_link(link_in_last_mail(VERIFY_PREFIX), VERIFY_PREFIX)


def _me_player(session: HeadlessSession) -> Any:
    headers = {} if session.base == BROWSER else app_headers(session.token)
    return session.client.get("/api/v1/me/player", headers=headers)


def _assert_signup_player(session: HeadlessSession) -> None:
    response = _me_player(session)
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["display_name"] == SIGNUP_FULL_NAME
    assert body["legal_name"] == SIGNUP_FULL_NAME
    assert (body["birth_year"], body["birth_month"]) == (1990, 6)
    assert body["gender_division"] == SIGNUP_GENDER_DIVISION
    assert (body["city"], body["region"]) == (
        SIGNUP_LOCATION["city"],
        SIGNUP_LOCATION["region"],
    )


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_verifying_in_another_session_creates_the_player(base: str) -> None:
    HeadlessSession(base).signup()
    key = _verify_key()

    other = HeadlessSession(base)
    assert other.post("auth/email/verify", {"key": key}).status_code in (200, 401)

    account = _account()
    assert Player.objects.filter(account=account).count() == 1
    assert not SignupHold.objects.exists()
    fresh = HeadlessSession(base)
    assert fresh.login(SESSION_EMAIL).status_code == 200
    _assert_signup_player(fresh)


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_after_a_password_reset_an_empty_create_makes_the_player(base: str) -> None:
    HeadlessSession(base).signup()
    verify_key = _verify_key()
    resetting = HeadlessSession(base)
    assert (
        resetting.post("auth/password/request", {"email": SESSION_EMAIL}).status_code
        == 200
    )
    reset_key = key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)
    resetting.post("auth/password/reset", {"key": reset_key, "password": NEW_PASSWORD})

    HeadlessSession(base).post("auth/email/verify", {"key": verify_key})

    # The password changed since signup: verification makes nothing, and
    # the player confirms the stored details (ADR 0094).
    assert not Player.objects.exists()
    fresh = HeadlessSession(base)
    assert fresh.login(SESSION_EMAIL, NEW_PASSWORD).status_code == 200
    headers = csrf_header(fresh.client) if base == BROWSER else app_headers(fresh.token)
    created = fresh.client.post(
        "/api/v1/me/player", {}, content_type="application/json", headers=headers
    )
    assert created.status_code == 201, created.content
    _assert_signup_player(fresh)
    assert not SignupHold.objects.exists()


def test_a_failed_create_keeps_the_row_and_verification_succeeds(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(**kwargs: object) -> Player:
        raise ValidationError({"first_name": ["Made-up refusal Zyqworth."]})

    monkeypatch.setattr(signup_module, "create_player", refuse)
    HeadlessSession(APP).signup()
    key = _verify_key()

    with caplog.at_level(logging.WARNING, logger="apps.players.signup"):
        HeadlessSession(APP).post("auth/email/verify", {"key": key})

    account = _account()
    assert EmailAddress.objects.get(user=account).verified
    assert not Player.objects.exists()
    assert SignupHold.objects.filter(account=account).exists()
    records = [r for r in caplog.records if r.name == "apps.players.signup"]
    assert len(records) == 1
    message = records[0].getMessage()
    assert "ValidationError" in message
    assert str(account.pk) in message
    for value in ("Zyqworth", SIGNUP_NAMES["first_name"], SESSION_EMAIL, "1990"):
        assert value not in message
    # The row stays for the create endpoint: an empty body makes the Player.
    monkeypatch.undo()
    session = HeadlessSession(APP)
    assert session.login(SESSION_EMAIL).status_code == 200
    created = session.client.post(
        "/api/v1/me/player",
        {},
        content_type="application/json",
        headers=app_headers(session.token),
    )
    assert created.status_code == 201, created.content
    _assert_signup_player(session)
    assert not SignupHold.objects.exists()


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_logout_before_verifying_still_makes_the_player(base: str) -> None:
    session = HeadlessSession(base)
    session.signup()
    key = _verify_key()
    session.logout()

    session.post("auth/email/verify", {"key": key})

    assert Player.objects.count() == 1
    fresh = HeadlessSession(base)
    assert fresh.login(SESSION_EMAIL).status_code == 200
    _assert_signup_player(fresh)


def test_a_player_aged_13_to_17_starts_private_with_first_l() -> None:
    year = timezone.now().year - 15
    HeadlessSession(APP).signup(birth_year=year, birth_month=1)

    HeadlessSession(APP).post("auth/email/verify", {"key": _verify_key()})

    player = Player.objects.get()
    first, last = SIGNUP_NAMES["first_name"], SIGNUP_NAMES["last_name"]
    assert player.display_name == f"{first} {last[0]}."
    privacy = player.privacy
    assert privacy.name_format == NameFormat.FIRST_LAST_INITIAL
    for setting in PlayerPrivacy.SETTINGS:
        assert getattr(privacy, setting) == Visibility.PRIVATE


def test_verifying_the_same_key_again_creates_no_second_player() -> None:
    HeadlessSession(APP).signup()
    key = _verify_key()

    HeadlessSession(APP).post("auth/email/verify", {"key": key})
    again = HeadlessSession(APP).post("auth/email/verify", {"key": key})

    # allauth refuses a used key: invalid_or_expired_key.
    assert again.status_code == 400
    assert Player.objects.count() == 1


def test_a_password_reset_after_the_player_exists_changes_nothing() -> None:
    HeadlessSession(APP).signup()
    HeadlessSession(APP).post("auth/email/verify", {"key": _verify_key()})
    player = Player.objects.get()

    resetting = HeadlessSession(APP)
    resetting.post("auth/password/request", {"email": SESSION_EMAIL})
    reset_key = key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)
    resetting.post("auth/password/reset", {"key": reset_key, "password": NEW_PASSWORD})

    assert list(Player.objects.values_list("pk", flat=True)) == [player.pk]


def test_a_change_of_address_on_an_account_with_a_player_creates_nothing() -> None:
    HeadlessSession(APP).signup()
    HeadlessSession(APP).post("auth/email/verify", {"key": _verify_key()})
    player = Player.objects.get()
    session = HeadlessSession(APP)
    assert session.login(SESSION_EMAIL).status_code == 200
    assert session.reauthenticate().status_code == 200
    new_address = "moved.player@example.org"
    assert session.post("account/email", {"email": new_address}).status_code == 200

    session.post("auth/email/verify", {"key": _verify_key()})

    account = _account_by(new_address)
    assert list(Player.objects.values_list("pk", flat=True)) == [player.pk]
    assert Player.objects.get().account_id == account.pk
    assert not SignupHold.objects.exists()


def test_verifying_an_added_address_that_is_not_the_login_leaves_the_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(**kwargs: object) -> Player:
        raise ValidationError({"first_name": ["Made-up refusal."]})

    monkeypatch.setattr(signup_module, "create_player", refuse)
    HeadlessSession(APP).signup()
    HeadlessSession(APP).post("auth/email/verify", {"key": _verify_key()})
    account = _account()
    monkeypatch.undo()
    extra = EmailAddress.objects.create(
        user=account, email="extra.player@example.org", verified=True, primary=False
    )

    assert create_player_from_hold(extra) is None
    assert not Player.objects.exists()
    assert SignupHold.objects.filter(account=account).exists()


def _account_by(email: str) -> Any:
    return get_user_model().objects.get_by_natural_key(email)
