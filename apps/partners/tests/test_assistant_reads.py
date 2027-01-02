"""Which credentials the operations for AI assistants take (issue #946, ADR
0159, ADR 0192), and what ends an API token there. Made-up data only.
"""

import logging
import re
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.db import connection
from django.test import Client, RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.tests.factories import enroll_totp
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    PASSWORD,
    HeadlessSession,
    run_on_commit_after_each_request,
)
from apps.accounts.tests.passkey_flows import use_passkey_settings
from apps.accounts.tests.sign_in_changes import ready
from apps.accounts.tests.test_session_lifetimes import DAY, _age
from apps.partners.approval import suspend_application
from apps.partners.assistant_auth import AssistantApiAuth
from apps.partners.auth import is_assistant_request
from apps.partners.linked_apps import public_app_id
from apps.partners.tests.assistant_flow import refresh, stored_tokens
from apps.partners.tests.assistant_reads import (
    MY_CODE,
    PATHS,
    api_token,
    api_token_for,
    assert_refused,
    bearer,
    read,
    signed_in,
)
from apps.partners.tests.exchange_flow import exchange, player_account, player_token
from apps.partners.tests.factories import assistant_application, reviewer
from apps.partners.token_exchange import revoke_secrets, rotate_secret
from apps.players.tests.factories import PlayerFactory
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.django_db


def _code(account: Any) -> str:
    code: str = account.player.public_code
    return code


# What the token does


def test_the_token_reads_as_its_player() -> None:
    account = player_account()

    response = read(MY_CODE, api_token(account))

    assert response.status_code == 200
    assert response.json()["player"] == _code(account)


def test_a_view_gets_the_account_itself_and_no_token() -> None:
    account = player_account()
    request = RequestFactory().get(MY_CODE, headers=bearer(api_token(account)))

    found = AssistantApiAuth()(request)

    assert type(found) is get_user_model()
    assert found == account
    assert request.user is found
    assert is_assistant_request(request)


def test_it_makes_and_changes_no_session() -> None:
    raw = api_token()

    with CaptureQueriesContext(connection) as queries:
        response = read(MY_CODE, raw)

    assert response.status_code == 200
    assert not response.cookies
    assert not Session.objects.exists()
    assert not [
        query["sql"]
        for query in queries
        if re.match(r"(INSERT|UPDATE|DELETE)", query["sql"])
    ]


# What is no credential


@pytest.mark.parametrize("path", PATHS.values(), ids=PATHS)
def test_no_credential_is_the_apps_401(path: str) -> None:
    assert_refused(Client().get(path.format(code="made-up")))


@pytest.mark.parametrize(
    "header",
    [
        "Bearer",
        "Bearer ",
        "Bearer made-up",
        "Bearer {raw} {raw}",
        "Bearer {raw}x",
        "Bearer {raw}\x00",
        "Bearer \x00",
        "Bearer \u00e9\u00ff",
        "Bearer " + "x" * 100_000,
        "Basic {raw}",
        "Token {raw}",
        "{raw}",
        "Bearer,{raw}",
    ],
    ids=lambda header: header[:20].encode("unicode_escape").decode(),
)
def test_a_header_that_holds_no_working_token_is_refused(header: str) -> None:
    raw = api_token()

    response = Client().get(
        MY_CODE, headers={"Authorization": header.replace("{raw}", raw)}
    )

    assert_refused(response)
    assert raw.encode() not in response.content


@pytest.mark.parametrize("scheme", ["bearer", "BEARER", "Bearer "])
def test_the_scheme_is_read_as_the_standard_says(scheme: str) -> None:
    response = Client().get(
        MY_CODE, headers={"Authorization": f"{scheme} {api_token()}"}
    )

    assert response.status_code == 200


def test_a_token_outside_the_header_is_refused() -> None:
    raw = api_token()
    for name in ("access_token", "token", "Authorization"):
        assert_refused(Client().get(MY_CODE, {name: raw}))
        assert_refused(
            Client().generic(
                "GET",
                MY_CODE,
                f"{name}={raw}",
                content_type="application/x-www-form-urlencoded",
            )
        )
    assert_refused(Client().get(MY_CODE, headers={"X-Session-Token": raw}))
    client = Client()
    client.cookies["sessionid"] = raw
    assert_refused(client.get(MY_CODE))


@pytest.mark.parametrize("path", PATHS.values(), ids=PATHS)
def test_the_assistants_own_token_is_refused(path: str) -> None:
    """The MCP server trades it first. It is never good for the API."""
    raw, token = player_token()

    assert_refused(read(path.format(code=_code(token.user)), raw))


def test_an_ungranted_method_is_no_sign_in() -> None:
    """Also when a later operation takes the class by mistake."""
    headers = bearer(api_token())
    for method in ("POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"):
        request = RequestFactory().generic(method, MY_CODE, headers=headers)
        assert AssistantApiAuth()(request) is None
        assert not is_assistant_request(request)


def test_neither_a_token_nor_a_header_is_logged(
    settings: Any, caplog: pytest.LogCaptureFixture
) -> None:
    settings.DEBUG = True
    raw = api_token()

    with caplog.at_level(logging.DEBUG):
        read(MY_CODE, raw)
        read(MY_CODE, f"{raw}x")
        Client().get(MY_CODE, headers={"Authorization": f"Made-up {raw}"})

    # The queries hold its hash, which opens nothing.
    assert raw not in caplog.text
    assert "Made-up" not in caplog.text


# A session and a token together


def test_a_session_wins_over_a_token() -> None:
    """The app's answer, as before the operations took tokens."""
    own, other = player_account(), player_account()

    response = signed_in(own).get(MY_CODE, headers=bearer(api_token(other)))

    assert response.json()["player"] == _code(own)


def test_a_session_works_beside_a_token_that_does_not(
    counter_store: CounterStore,
) -> None:
    own = player_account()

    response = signed_in(own).get(MY_CODE, headers=bearer("made-up"))

    assert response.json()["player"] == _code(own)
    assert counter_store.refusals() == {}


@pytest.mark.parametrize("same_player", [True, False])
def test_a_token_never_rescues_a_held_session(same_player: bool, settings: Any) -> None:
    account = player_account()
    token = api_token(account if same_player else player_account())
    session = signed_in(account)
    settings.TERMS_OF_SERVICE_VERSION += 1

    response = session.get(MY_CODE, headers=bearer(token))

    assert response.status_code == 403
    assert response.json()["code"] == "agreements_required"


def test_a_token_works_beside_a_session_that_ended() -> None:
    account = player_account()

    response = Client().get(
        MY_CODE, headers={"X-Session-Token": "made-up", **bearer(api_token(account))}
    )

    assert response.json()["player"] == _code(account)


def _past_its_lifetime(browser: HeadlessSession, account: Any) -> None:
    _age(browser, settings.SESSION_MAX_AGE_DAYS * DAY + 60, 60)


def _account_inactive(browser: HeadlessSession, account: Any) -> None:
    get_user_model().objects.filter(pk=account.pk).update(is_active=False)


@pytest.mark.parametrize("end", [_past_its_lifetime, _account_inactive])
def test_a_token_works_beside_a_cookie_that_ended(
    end: Callable[[HeadlessSession, Any], None],
) -> None:
    """A browser's cookie of another player: the answer is the token's."""
    other, player = player_account(), player_account()
    other.set_password(PASSWORD)
    other.save()
    EmailAddress.objects.create(
        user=other, email=other.email, primary=True, verified=True
    )
    browser = HeadlessSession(BROWSER)
    assert browser.login(other.email).status_code == 200
    headers = bearer(api_token(player))

    def reads_as() -> Any:
        return browser.client.get(MY_CODE, headers=headers).json()["player"]

    assert reads_as() == _code(other)
    end(browser, other)
    assert reads_as() == _code(player)


# What ends it


class Connected:
    """A player with one assistant, and a live API token from it."""

    def __init__(self, account: Any = None) -> None:
        self.application = assistant_application()
        self.account = account or player_account()
        raw, self.raw_refresh = stored_tokens(self.application, account=self.account)
        self.token = api_token_for(raw)
        assert read(MY_CODE, self.token).status_code == 200


def _remove(connected: Connected) -> None:
    app = public_app_id(connected.application)
    response = signed_in(connected.account).delete(f"/api/v1/me/linked-apps/{app}")
    assert response.status_code == 204


def _suspend(connected: Connected) -> None:
    assert suspend_application(
        connected.application, actor=reviewer(), reason="Made-up reason"
    )


def _refresh(connected: Connected) -> None:
    assert refresh(connected.application, connected.raw_refresh).status_code == 200


def _revoke_the_secret(connected: Connected) -> None:
    assert revoke_secrets() == 1


def _turn_off_the_account(connected: Connected) -> None:
    get_user_model().objects.filter(pk=connected.account.pk).update(is_active=False)


@pytest.mark.parametrize(
    "end", [_remove, _suspend, _refresh, _revoke_the_secret, _turn_off_the_account]
)
def test_what_ends_the_token_ends_it_at_once(end: Callable[[Connected], None]) -> None:
    connected = Connected()

    end(connected)

    assert_refused(read(MY_CODE, connected.token))


def test_a_change_of_password_ends_it_at_once(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_passkey_settings(settings)
    run_on_commit_after_each_request(monkeypatch)
    change = ready("password_changed", APP)
    PlayerFactory.create(account=change.account)
    connected = Connected(change.account)

    change.act()

    assert_refused(read(MY_CODE, connected.token))


def test_it_works_for_60_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    at = {"now": timezone.now()}
    monkeypatch.setattr(timezone, "now", lambda: at["now"])
    raw = api_token()

    at["now"] += timedelta(seconds=59)
    assert read(MY_CODE, raw).status_code == 200

    at["now"] += timedelta(seconds=1)
    assert_refused(read(MY_CODE, raw))


# A hold


def test_a_hold_counts_from_the_next_exchange(settings: Any) -> None:
    """So for up to 60 seconds the token from before it still reads."""
    secret = rotate_secret().raw
    raw, token = player_token()
    before = exchange(raw, secret).json()["access_token"]

    settings.TERMS_OF_SERVICE_VERSION += 1

    assert signed_in(token.user).get(MY_CODE).status_code == 403
    assert read(MY_CODE, before).status_code == 200
    held = exchange(raw, secret)
    assert held.status_code == 403
    assert held.json()["reason"] == "agreements_required"


def test_an_account_with_two_factor_reads_with_no_session() -> None:
    account = player_account()
    account.is_staff = True
    account.save(update_fields=["is_staff"])
    enroll_totp(account)

    assert read(MY_CODE, api_token(account)).status_code == 200


# What is counted


def test_only_a_refused_api_token_is_counted(counter_store: CounterStore) -> None:
    raw = api_token()
    counter_store.hashes.clear()
    assert read(MY_CODE, raw).status_code == 200
    assert_refused(Client().get(MY_CODE))
    assert_refused(Client().get(MY_CODE, headers={"Authorization": "Basic made-up"}))
    assert counter_store.refusals() == {}

    assert_refused(read(MY_CODE, "made-up"))
    assert_refused(Client().get(MY_CODE, headers={"Authorization": "Bearer"}))

    # One total: any stranger can send junk.
    assert counter_store.refusals() == {"api_tokens": 2}
