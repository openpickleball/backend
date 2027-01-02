"""A change to how a player signs in ends every AI assistant's access to
their Account (issue #944, ADR 0191).

A new password, however it is set, and a first two-factor method. Somebody
who briefly had the Account may have connected an assistant to it. Each
change here goes through its real view. Platforms keep their tokens. Made-up
data only.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from django.contrib.sessions.backends.base import UpdateError
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from oauthlib.common import Request  # type: ignore[import-untyped]

from apps.accounts.sign_in_methods import (
    SignInMethodChange,
    report_sign_in_change,
    sign_in_method_changed,
)
from apps.accounts.tests.admin import sign_in_to_admin, staff_with_totp
from apps.accounts.tests.factories import UserFactory, totp_code
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    NEW_PASSWORD,
    run_on_commit_after_each_request,
)
from apps.accounts.tests.passkey_flows import (
    creation_options,
    new_passkey,
    post_registration,
    use_passkey_settings,
    verified_account,
)
from apps.accounts.tests.sign_in_changes import (
    CHANGES,
    TOTP_PATH,
    past_mfa,
    past_passkey,
    ready,
)
from apps.audit.models import AuditAction, AuditEvent
from apps.partners import linked_apps
from apps.partners.linking import create_link_request
from apps.partners.models import LinkConsent, LinkRequest, PartnerApplication
from apps.partners.oauth import PartnerOAuth2Validator
from apps.partners.scopes import ASSISTANT_RESOURCE
from apps.partners.tests.assistant_flow import (
    SCOPE,
    Grant,
    exchange,
    live_tokens,
    refresh,
    stored_code,
    stored_tokens,
)
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    assistant_application,
    linking_application,
)
from apps.partners.tests.linking_flow import STATE, pkce
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

ENDING = {
    "password_changed",
    "password_set",
    "password_reset",
    "totp_added",
    "passkey_added",
}
SET = {
    "usable_password": "true",
    "password1": NEW_PASSWORD,
    "password2": NEW_PASSWORD,
}
TURN_OFF = {"usable_password": "false", "unset-password": "1"}


class MadeUpError(RuntimeError):
    pass


@pytest.fixture(autouse=True)
def _sign_in(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    use_passkey_settings(settings)
    # A reset needs its email, sent on commit.
    run_on_commit_after_each_request(monkeypatch)


def _works(access: str) -> bool:
    """Whether the library still finds the access token valid."""
    valid: bool = PartnerOAuth2Validator().validate_bearer_token(
        access, [SCOPE], Request(ASSISTANT_RESOURCE)
    )
    return valid


@dataclass
class Held:
    """What an assistant holds for one player: a token pair, a code not yet
    exchanged, a remembered consent, and a consent page left open."""

    application: PartnerApplication
    account: Any
    access: str
    raw: str
    code: tuple[str, str]

    def rows(self) -> tuple[int, int, int, int]:
        mine = {"application": self.application}
        return (
            live_tokens(self.application),
            Grant.objects.filter(**mine).count(),
            LinkConsent.objects.filter(**mine).count(),
            LinkRequest.objects.filter(**mine).count(),
        )

    def is_whole(self) -> bool:
        return _works(self.access) and self.rows() == (2, 1, 1, 1)

    def is_gone(self) -> bool:
        return not _works(self.access) and self.rows() == (0, 0, 0, 0)

    def nothing_works(self) -> None:
        for response in (
            refresh(self.application, self.raw),
            exchange(self.application, *self.code),
        ):
            assert response.status_code == 400, response.content
            assert response.json()["error"] == "invalid_grant"


def _held(application: PartnerApplication, account: Any) -> Held:
    scope = SCOPE if application.is_assistant else "profile:read"
    access, raw = stored_tokens(application, scope, account)
    code = stored_code(application, scope, account=account)
    now = timezone.now()
    LinkConsent.objects.create(
        account=account,
        application=application,
        scope=scope,
        first_granted_at=now,
        granted_at=now,
    )
    create_link_request(
        account=account,
        application=application,
        redirect_uri=LINKING_REDIRECT_URI,
        scopes=[scope],
        state=STATE,
        code_challenge=pkce()[1],
        resource=ASSISTANT_RESOURCE if application.is_assistant else "",
    )
    held = Held(application, account, access, raw, code)
    assert held.rows() == (2, 1, 1, 1)
    return held


def _ended() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=AuditAction.OAUTH_LINK_END))


@pytest.mark.parametrize(
    ("name", "base"), [change for change in CHANGES if change[0] in ENDING]
)
def test_the_change_ends_every_assistants_access(name: str, base: str) -> None:
    change = ready(name, base)
    assistants = [_held(assistant_application(), change.account) for _ in range(2)]
    platform = _held(linking_application(), change.account)
    other = _held(assistant_application(), UserFactory.create())
    assert all(_works(held.access) for held in assistants)

    change.act()

    for held in assistants:
        assert held.is_gone()
        held.nothing_works()
    assert platform.rows() == (2, 1, 1, 1)
    assert other.is_whole()
    assert [(event.after or {})["change"] for event in _ended()] == [name] * 2


@pytest.mark.parametrize(
    ("name", "base"), [change for change in CHANGES if change[0] not in ENDING]
)
def test_any_other_change_ends_nothing(name: str, base: str) -> None:
    change = ready(name, base)
    held = _held(assistant_application(), change.account)

    change.act()

    assert held.is_whole()
    assert _ended() == []


@pytest.mark.parametrize("data", [SET, TURN_OFF])
def test_a_password_staff_set_or_turn_off_ends_them(data: dict[str, str]) -> None:
    staff, secret = staff_with_totp(is_superuser=True)
    target = verified_account()
    held = _held(assistant_application(), target)
    of_staff = _held(assistant_application(), staff)
    session = sign_in_to_admin(staff, secret)

    response = session.client.post(
        reverse("admin:auth_user_password_change", args=[target.pk]),
        data,
        headers=session._headers(),
    )

    assert response.status_code == 302
    assert held.is_gone()
    assert of_staff.is_whole()


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_passkey_beside_an_authenticator_app_ends_nothing(base: str) -> None:
    account = verified_account()
    session, _ = past_mfa(base, account)
    credential = new_passkey().register(creation_options(session))
    held = _held(assistant_application(), account)

    assert post_registration(session, credential, "Phone").status_code == 200

    assert held.is_whole()


def test_an_authenticator_app_beside_a_passkey_ends_nothing() -> None:
    account = verified_account()
    session = past_passkey(BROWSER, account)
    secret = session.get(TOTP_PATH).json()["meta"]["secret"]
    held = _held(assistant_application(), account)

    response = session.post(TOTP_PATH, {"code": totp_code(secret)})

    assert response.status_code == 200, response.content
    assert held.is_whole()


# What is recorded.


def _report(account: Any) -> None:
    with transaction.atomic():
        report_sign_in_change(account.pk, SignInMethodChange.PASSWORD_CHANGED)


def test_one_event_for_each_assistant_names_no_person() -> None:
    player = PlayerFactory.create()
    held = _held(assistant_application(), player.account)
    client_id = held.application.client_id

    _report(player.account)

    [event] = _ended()
    assert (event.actor_user_id, event.reason) == (None, "")
    assert event.target_object_id == str(player.pk)
    assert event.before == {"client_id": client_id, "scopes": [SCOPE]}
    assert event.after == {
        "client_id": client_id,
        "credentials_ended": 3,
        "change": "password_changed",
    }


def test_the_event_of_an_account_with_no_player_names_the_account() -> None:
    account = UserFactory.create()
    _held(assistant_application(), account)

    _report(account)

    [event] = _ended()
    assert event.target_object_id == str(account.pk)
    assert event.target_content_type.model_class() is type(account)


def test_nothing_left_to_end_records_nothing() -> None:
    account = UserFactory.create()
    held = _held(assistant_application(), account)
    _report(account)

    _report(account)

    assert held.is_gone()
    assert len(_ended()) == 1


def test_an_account_with_no_assistant_is_locked_before_the_look() -> None:
    """A first assistant could be allowed while the change runs."""
    account = UserFactory.create()
    _held(linking_application(), account)

    with CaptureQueriesContext(connection) as queries:
        linked_apps.end_assistant_access(
            account.pk, SignInMethodChange.PASSWORD_CHANGED
        )

    first, *rest = [query["sql"] for query in queries]
    assert first.endswith("FOR UPDATE")
    assert not any("FOR " in sql for sql in rest)
    assert _ended() == []


# Together with the change, or not at all.


def _act_and_fail(act: Callable[[], Any]) -> None:
    # A session whose new key was rolled back too may fail to save after.
    with pytest.raises((MadeUpError, UpdateError)):
        act()


def test_a_change_that_is_undone_ends_nothing() -> None:
    account = UserFactory.create()
    held = _held(assistant_application(), account)

    def undo() -> None:
        with transaction.atomic():
            report_sign_in_change(account.pk, SignInMethodChange.PASSWORD_CHANGED)
            assert held.is_gone()
            raise MadeUpError

    _act_and_fail(undo)

    assert held.is_whole()


def test_an_ending_that_fails_undoes_the_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    change = ready("password_changed", APP)
    held = _held(assistant_application(), change.account)
    before = change.account.password

    def fail(*args: Any, **kwargs: Any) -> None:
        raise MadeUpError

    monkeypatch.setattr(linked_apps, "revoke_account_tokens", fail)

    _act_and_fail(change.act)

    change.account.refresh_from_db()
    assert change.account.password == before
    assert held.is_whole()


def test_the_receiver_is_connected_once() -> None:
    uids = [str(key[0]) for key, *_ in sign_in_method_changed.receivers]
    assert uids.count("apps.partners.end_access_on_sign_in_change") == 1


def test_an_old_revoked_token_is_no_access() -> None:
    """A removal keeps revoked refresh tokens; they are nothing to end."""
    account = UserFactory.create()
    application = assistant_application()
    stored_tokens(application, account=account)
    linked_apps.revoke_linked_app(account, application.client_id)

    _report(account)

    assert _ended() == []
