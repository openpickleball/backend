"""What ends an AI assistant's access ends its API tokens at once (issues
#944 and #945, ADR 0189, ADR 0191).

A change of password and a first two-factor method, each through its real
view, and the end of the 90 days, with tokens from the real token endpoint.
The API token is live right before each. Made-up data only.
"""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.accounts.tests.headless import run_on_commit_after_each_request
from apps.accounts.tests.passkey_flows import use_passkey_settings
from apps.accounts.tests.sign_in_changes import CHANGES, ready
from apps.partners import assistant_connections
from apps.partners.models import AssistantApiToken, AssistantConnection
from apps.partners.tests import assistant_flow
from apps.partners.tests.assistant_flow import Grant, stored_code, stored_tokens
from apps.partners.tests.exchange_flow import exchange, player_account
from apps.partners.tests.factories import assistant_application
from apps.partners.token_exchange import find_api_token, rotate_secret
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

ENDING = {
    "password_changed",
    "password_set",
    "password_reset",
    "totp_added",
    "passkey_added",
}


@pytest.fixture
def secret() -> str:
    return rotate_secret().raw


def _api_token(raw: str, secret: str) -> str:
    response = exchange(raw, secret)
    assert response.status_code == 200, response.content
    token: str = response.json()["access_token"]
    assert find_api_token(token) is not None
    return token


def _refused(raw: str, secret: str) -> None:
    response = exchange(raw, secret)
    assert response.status_code == 400, response.content
    assert response.json()["reason"] == "invalid_subject_token"


@pytest.mark.parametrize(
    ("name", "base"), [change for change in CHANGES if change[0] in ENDING]
)
def test_a_new_password_or_first_two_factor_method_ends_it(
    name: str,
    base: str,
    secret: str,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_passkey_settings(settings)
    # A reset needs its email, sent on commit.
    run_on_commit_after_each_request(monkeypatch)
    change = ready(name, base)
    PlayerFactory.create(account=change.account)
    application = assistant_application()
    raw, _ = stored_tokens(application, account=change.account)
    other_raw, _ = stored_tokens(application, account=player_account())
    api_token, other = _api_token(raw, secret), _api_token(other_raw, secret)

    change.act()

    assert find_api_token(api_token) is None
    _refused(raw, secret)
    # Another player of the same assistant keeps theirs.
    assert find_api_token(other) is not None


@pytest.mark.parametrize("step", ["code", "refresh"])
def test_it_never_outlives_the_90_days(
    step: str, secret: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """20 seconds before the end, both tokens get 20 seconds or less."""
    application, account = assistant_application(), player_account()
    allowed_at = (
        timezone.now()
        - assistant_connections.CONNECTION_LIFETIME
        + timedelta(seconds=20)
    )
    if step == "code":
        code = stored_code(application, account=account)
        Grant.objects.update(created=allowed_at)
        signed = assistant_flow.exchange(application, *code)
    else:
        _, raw_refresh = stored_tokens(
            application, account=account, allowed_at=allowed_at
        )
        signed = assistant_flow.refresh(application, raw_refresh)
    assert signed.status_code == 200, signed.content
    raw = signed.json()["access_token"]
    ends_at = assistant_connections.ends_at(
        AssistantConnection.objects.get().allowed_at
    )

    api_token = _api_token(raw, secret)

    assert AssistantApiToken.objects.get().expires_at <= ends_at
    at = {"now": ends_at - timedelta(milliseconds=1500)}
    monkeypatch.setattr(timezone, "now", lambda: at["now"])
    assert find_api_token(api_token) is not None
    at["now"] = ends_at
    assert find_api_token(api_token) is None
    _refused(raw, secret)
