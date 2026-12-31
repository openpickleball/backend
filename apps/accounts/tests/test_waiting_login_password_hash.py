"""How a login waiting at the MFA step is tied to its password (#801).

``test_fix_waiting_login_after_reset.py`` shows that a password change
ends it. These tests show what does not end it, and the edges: a login
with no noted hash, a rotated ``SECRET_KEY``, a passkey, and a password
changed at the same moment. Made-up data only.
"""

import threading
from typing import Any

import pytest
from allauth.account.internal.stagekit import LOGIN_SESSION_KEY
from allauth.account.models import EmailAddress
from allauth.mfa.stages import AuthenticateStage as AllauthStage
from allauth.socialaccount.models import SocialAccount
from allauth.usersessions.models import UserSession

from apps.accounts import session_views, social_adapter
from apps.accounts.adapter import AccountAdapter
from apps.accounts.stages import AuthenticateStage
from apps.accounts.tests.factories import UserFactory, enroll_totp, totp_code
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    NEW_PASSWORD,
    PASSWORD,
    RESET_PREFIX,
    HeadlessSession,
    key_from_link,
    link_in_last_mail,
)
from apps.accounts.tests.passkey_flows import (
    AUTHENTICATE_PATH,
    added,
    new_passkey,
    passkeys,
    request_options,
    use_passkey_settings,
)
from apps.accounts.tests.social import provider_login
from apps.partners.tests.admin_overlap import in_thread, waits_on_a_lock

EMAIL = "still.waiting@example.org"
UID = 9191
CODE_PATH = "auth/2fa/authenticate"
BOTH_CLIENTS = pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])


def _account() -> Any:
    account = UserFactory.create(email=EMAIL, password=PASSWORD)
    EmailAddress.objects.create(user=account, email=EMAIL, primary=True, verified=True)
    return account


def _waiting(base: str) -> HeadlessSession:
    session = HeadlessSession(base)
    assert session.login(EMAIL).status_code == 401
    assert _stage_state(session)["authentication_required"]
    return session


def _stage_state(session: HeadlessSession) -> dict[str, Any]:
    stages = session.store()[LOGIN_SESSION_KEY]["state"]["stages"]
    state: dict[str, Any] = stages[AuthenticateStage.key]["data"]
    return state


def _assert_no_waiting_login(session: HeadlessSession, response: Any) -> None:
    assert response.status_code == 401, response.content
    flows = response.json()["data"]["flows"]
    assert not any(flow.get("is_pending") for flow in flows)
    assert LOGIN_SESSION_KEY not in session.store()
    assert session.get("auth/session").status_code == 401


def test_opens_stage_replaces_allauths_in_the_same_place() -> None:
    stages = AccountAdapter().get_login_stages()

    path = f"{AuthenticateStage.__module__}.{AuthenticateStage.__qualname__}"
    assert stages[-1] == path
    assert f"{AllauthStage.__module__}.{AllauthStage.__qualname__}" not in stages


@pytest.mark.django_db
@BOTH_CLIENTS
def test_a_waiting_password_login_finishes_with_no_change(base: str) -> None:
    secret = enroll_totp(_account()).secret
    session = _waiting(base)

    assert session.post(CODE_PATH, {"code": totp_code(secret)}).status_code == 200
    assert session.get("auth/session").status_code == 200


@pytest.mark.django_db
def test_a_waiting_provider_login_finishes_with_no_change() -> None:
    account = _account()
    secret = enroll_totp(account).secret
    SocialAccount.objects.create(user=account, provider="dummy", uid=str(UID))
    session = HeadlessSession(BROWSER)
    provider_login(session, uid=UID)

    assert session.post(CODE_PATH, {"code": totp_code(secret)}).status_code == 200
    assert session.get("auth/session").status_code == 200


@pytest.mark.django_db
@BOTH_CLIENTS
def test_the_noted_hash_is_never_sent(base: str) -> None:
    account = _account()
    enroll_totp(account)
    session = HeadlessSession(base)

    answers = [session.login(EMAIL), session.get("auth/session")]

    noted = account.get_session_auth_hash()
    assert noted in _stage_state(session).values()
    assert not any(noted in answer.content.decode() for answer in answers)


@pytest.mark.django_db
@BOTH_CLIENTS
def test_a_waiting_login_with_no_noted_hash_is_refused(base: str) -> None:
    secret = enroll_totp(_account()).secret
    session = _waiting(base)
    # As allauth's own stage stored it before #801.
    store = session.store()
    store[LOGIN_SESSION_KEY]["state"]["stages"][AuthenticateStage.key]["data"] = {
        "authentication_required": True
    }
    store.save()

    response = session.post(CODE_PATH, {"code": totp_code(secret)})

    _assert_no_waiting_login(session, response)


@pytest.mark.django_db
@BOTH_CLIENTS
def test_a_rotated_secret_key_keeps_a_waiting_login(base: str, settings: Any) -> None:
    secret = enroll_totp(_account()).secret
    session = _waiting(base)
    settings.SECRET_KEY_FALLBACKS = [settings.SECRET_KEY]
    settings.SECRET_KEY = "a-new-made-up-secret-key-for-this-test-only"

    assert session.post(CODE_PATH, {"code": totp_code(secret)}).status_code == 200


@pytest.mark.django_db
@BOTH_CLIENTS
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_a_password_change_refuses_a_waiting_passkey_step(
    base: str, method: str, settings: Any
) -> None:
    use_passkey_settings(settings)
    account = _account()
    passkey = new_passkey()
    owner = added(BROWSER, account, passkey)
    session = _waiting(base)
    credential = passkey.sign_in(request_options(session, AUTHENTICATE_PATH))
    changed = owner.post(
        "account/password/change",
        {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )
    assert changed.status_code == 200, changed.content
    assert passkeys(account)

    if method == "GET":
        response = session.get(AUTHENTICATE_PATH)
    else:
        response = session.post(AUTHENTICATE_PATH, {"credential": credential})

    _assert_no_waiting_login(session, response)


@pytest.mark.django_db
@BOTH_CLIENTS
def test_a_password_changed_while_the_login_starts_is_refused(
    base: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The change commits after the old password was checked and before the
    login waits, so the login never waits, and the right code is refused
    too."""
    account = _account()
    secret = enroll_totp(account).secret
    original = AccountAdapter.authenticate

    def checked_then_changed(self: Any, *args: Any, **credentials: Any) -> Any:
        user = original(self, *args, **credentials)
        account.set_password(NEW_PASSWORD)
        account.save()
        return user

    monkeypatch.setattr(AccountAdapter, "authenticate", checked_then_changed)
    session = HeadlessSession(base)
    _assert_no_waiting_login(session, session.login(EMAIL))

    response = session.post(CODE_PATH, {"code": totp_code(secret)})

    _assert_no_waiting_login(session, response)


@pytest.mark.django_db(transaction=True)
def test_a_code_sent_during_the_reset_waits_and_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account = _account()
    secret = enroll_totp(account).secret
    session = _waiting(BROWSER)
    owner = HeadlessSession(BROWSER)
    asked = owner.post("auth/password/request", {"email": EMAIL})
    assert asked.status_code == 200
    key = key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)
    # Pause the reset once it holds the Account. Audit Events cannot be
    # deleted after the test, so none is recorded.
    reached = threading.Event()
    release = threading.Event()

    def paused(**kwargs: object) -> None:
        reached.set()
        assert release.wait(timeout=20)

    monkeypatch.setattr(session_views, "record_event", paused)
    monkeypatch.setattr(social_adapter, "record_event", lambda **kwargs: None)
    resets: list[Any] = []
    codes: list[Any] = []

    resetting = in_thread(
        lambda: owner.post(
            "auth/password/reset", {"key": key, "password": NEW_PASSWORD}
        ),
        resets,
    )
    assert reached.wait(timeout=20)
    sending = in_thread(
        lambda: session.post(CODE_PATH, {"code": totp_code(secret)}), codes
    )
    waited = waits_on_a_lock()
    release.set()
    resetting.join(timeout=30)
    sending.join(timeout=30)

    assert waited
    assert [answer.status_code for answer in resets] == [401]
    assert len(codes) == 1
    _assert_no_waiting_login(session, codes[0])
    assert not UserSession.objects.filter(user=account).exists()
