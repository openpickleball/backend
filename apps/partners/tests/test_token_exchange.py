"""Trading a player's token for a 60 second API token (issue #945, ADR
0189): which tokens pass, how long the new one lives, what holds an Account
back, and what ends a token. Made-up data only.
"""

import hashlib
from datetime import datetime, timedelta
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.mfa import has_mfa
from apps.accounts.models import AgreementAcceptance
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.partners import token_exchange
from apps.partners.approval import revoke_account_tokens
from apps.partners.models import (
    AssistantApiToken,
    McpServerSecret,
    PartnerApplication,
)
from apps.partners.scopes import ASSISTANT_RESOURCE
from apps.partners.tests.exchange_flow import (
    player_account,
    player_token,
)
from apps.partners.tests.factories import (
    assistant_application,
    linking_application,
)
from apps.partners.token_exchange import (
    BadPlayerToken,
    BadServerSecret,
    Exchanged,
    Held,
    HoldReason,
    delete_expired_api_tokens,
    find_api_token,
    live_secret,
)
from apps.players.models import Player

pytestmark = pytest.mark.django_db


@pytest.fixture
def secret() -> McpServerSecret:
    found = live_secret(token_exchange.rotate_secret().raw)
    assert found is not None
    return found


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> dict[str, datetime]:
    """A clock the test moves."""
    at = {"now": timezone.now()}
    monkeypatch.setattr(timezone, "now", lambda: at["now"])
    return at


def _exchange(raw: str, secret: McpServerSecret) -> Exchanged:
    return token_exchange.exchange(raw, secret, lambda account_id: None)


def _refused(raw: str, secret: McpServerSecret) -> None:
    counted: list[int] = []
    with pytest.raises(BadPlayerToken):
        token_exchange.exchange(raw, secret, counted.append)
    # A refused token never uses up a player's limit.
    assert counted == []
    assert not AssistantApiToken.objects.exists()


# What passes


def test_a_good_token_gets_an_api_token_for_its_player(
    secret: McpServerSecret,
) -> None:
    raw, stored = player_token()
    counted: list[int] = []

    exchanged = token_exchange.exchange(raw, secret, counted.append)

    found = find_api_token(exchanged.access_token)
    assert found is not None
    assert found.player_token == stored
    assert found.player_token.user == stored.user
    assert found.player_token.application == stored.application
    assert counted == [stored.user_id]


def test_only_hashes_are_stored_and_the_result_hides_the_token(
    secret: McpServerSecret,
) -> None:
    raw, _ = player_token()

    exchanged = _exchange(raw, secret)

    row = AssistantApiToken.objects.get()
    assert row.token_hash == hashlib.sha256(exchanged.access_token.encode()).hexdigest()
    assert exchanged.access_token not in repr(exchanged)
    assert exchanged.access_token != raw


def test_each_exchange_gives_another_token(secret: McpServerSecret) -> None:
    raw, _ = player_token()

    tokens = {_exchange(raw, secret).access_token for _ in range(3)}

    assert len(tokens) == 3
    assert all(find_api_token(token) for token in tokens)


# Which tokens do not


@pytest.mark.parametrize(
    "resource",
    [
        [],
        ["https://mcp.openpb.org/mcp/"],
        ["https://MCP.openpb.org/mcp"],
        ["https://mcp.openpb.org"],
        ["https://api.openpb.org"],
        [ASSISTANT_RESOURCE, "https://api.openpb.org"],
        [ASSISTANT_RESOURCE, ASSISTANT_RESOURCE],
    ],
)
def test_a_token_for_anything_but_this_server_is_refused(
    resource: list[str], secret: McpServerSecret
) -> None:
    _refused(player_token(resource=resource)[0], secret)


@pytest.mark.parametrize(
    "scope",
    [
        "",
        "profile:read",
        "players:read profile:read",
        "profile:read players:read",
        "players:read players:read",
        "Players:read",
        "players:read:all",
    ],
)
def test_a_token_with_any_other_scope_is_refused(
    scope: str, secret: McpServerSecret
) -> None:
    _refused(player_token(scope=scope)[0], secret)


@pytest.mark.parametrize("raw", ["", "made-up", "\x00", "\u00e9\u4e16", "x" * 100_000])
def test_an_unknown_token_is_refused(raw: str, secret: McpServerSecret) -> None:
    player_token()
    _refused(raw, secret)


def test_an_expired_token_is_refused(
    secret: McpServerSecret, clock: dict[str, datetime]
) -> None:
    raw, _ = player_token(expires_in=timedelta(seconds=30))

    clock["now"] += timedelta(seconds=30)

    _refused(raw, secret)


def _suspend(application: PartnerApplication) -> None:
    application.suspended_at = timezone.now()
    application.save(update_fields=["suspended_at"])


def _withdraw(application: PartnerApplication) -> None:
    PartnerApplication.objects.filter(pk=application.pk).update(
        linking_approved_at=None, linking_approved_by=None
    )


@pytest.mark.parametrize("end", [_suspend, _withdraw])
def test_a_token_of_an_assistant_that_lost_an_approval_is_refused(
    end: Any, secret: McpServerSecret
) -> None:
    application = assistant_application()
    raw, _ = player_token(application)
    end(application)
    _refused(raw, secret)


def test_a_platforms_token_is_refused(secret: McpServerSecret) -> None:
    """Also one that holds what no real sign-in gives it, an assistant's scope
    and resource together: the kind of application decides by itself."""
    raw, stored = player_token(linking_application())
    assert (stored.scope, stored.resource) == ("players:read", [ASSISTANT_RESOURCE])
    _refused(raw, secret)


def test_a_token_with_no_account_or_no_application_is_refused(
    secret: McpServerSecret,
) -> None:
    for field in ("user", "application"):
        raw, stored = player_token()
        type(stored).objects.filter(pk=stored.pk).update(**{field: None})
        _refused(raw, secret)


def test_an_inactive_account_is_refused(secret: McpServerSecret) -> None:
    raw, stored = player_token()
    type(stored.user).objects.filter(pk=stored.user_id).update(is_active=False)
    _refused(raw, secret)


def test_an_account_that_could_not_link_is_refused(secret: McpServerSecret) -> None:
    _refused(player_token(account=UserFactory.create())[0], secret)

    account = player_account()
    raw, _ = player_token(account=account)
    Player.objects.filter(account=account).update(birth_year=None, birth_month=None)
    _refused(raw, secret)


def test_an_api_token_cannot_be_exchanged(secret: McpServerSecret) -> None:
    raw = _exchange(player_token()[0], secret).access_token

    with pytest.raises(BadPlayerToken):
        _exchange(raw, secret)


# How long it lives


def test_it_lives_60_seconds(
    secret: McpServerSecret, clock: dict[str, datetime]
) -> None:
    exchanged = _exchange(player_token()[0], secret)
    assert exchanged.expires_in == 60

    clock["now"] += timedelta(seconds=59)
    assert find_api_token(exchanged.access_token) is not None
    clock["now"] += timedelta(seconds=1)
    assert find_api_token(exchanged.access_token) is None


def test_it_never_outlives_the_players_token(
    secret: McpServerSecret, clock: dict[str, datetime]
) -> None:
    raw, stored = player_token(expires_in=timedelta(seconds=20, milliseconds=700))

    exchanged = _exchange(raw, secret)

    assert exchanged.expires_in == 20
    assert AssistantApiToken.objects.get().expires_at == stored.expires
    clock["now"] += timedelta(seconds=21)
    assert find_api_token(exchanged.access_token) is None


def test_the_lookup_checks_the_players_tokens_own_end(
    secret: McpServerSecret, clock: dict[str, datetime]
) -> None:
    raw, stored = player_token()
    exchanged = _exchange(raw, secret)
    stored.expires = clock["now"] + timedelta(seconds=10)
    stored.save(update_fields=["expires"])

    clock["now"] += timedelta(seconds=9)
    assert find_api_token(exchanged.access_token) is not None
    clock["now"] += timedelta(seconds=1)
    assert find_api_token(exchanged.access_token) is None


def test_it_never_outlives_the_servers_secret(
    secret: McpServerSecret, clock: dict[str, datetime]
) -> None:
    token_exchange.rotate_secret()
    clock["now"] += token_exchange.SECRET_OVERLAP - timedelta(seconds=20)

    exchanged = _exchange(player_token()[0], secret)

    assert exchanged.expires_in == 20
    assert AssistantApiToken.objects.get().expires_at == clock["now"] + timedelta(
        seconds=20
    )
    clock["now"] += timedelta(seconds=19)
    assert find_api_token(exchanged.access_token) is not None
    clock["now"] += timedelta(seconds=1)
    assert find_api_token(exchanged.access_token) is None


def test_no_setting_makes_it_longer(settings: Any, secret: McpServerSecret) -> None:
    settings.OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS = 3600
    settings.OAUTH2_PROVIDER = {
        **settings.OAUTH2_PROVIDER,
        "ACCESS_TOKEN_EXPIRE_SECONDS": 3600,
    }
    settings.API_TOKEN_SECONDS = 3600

    assert _exchange(player_token()[0], secret).expires_in == 60


# What ends it


def test_it_ends_with_the_token_it_came_from(secret: McpServerSecret) -> None:
    raw, stored = player_token()
    exchanged = _exchange(raw, secret)
    other = _exchange(player_token()[0], secret)

    stored.revoke()

    assert find_api_token(exchanged.access_token) is None
    assert find_api_token(other.access_token) is not None


def test_a_row_left_without_its_players_token_is_dead(
    secret: McpServerSecret,
) -> None:
    raw, stored = player_token()
    exchanged = _exchange(raw, secret)

    # As a removal that did not see the row leaves it.
    type(stored).objects.filter(pk=stored.pk)._raw_delete("default")

    assert AssistantApiToken.objects.exists()
    assert find_api_token(exchanged.access_token) is None


@pytest.mark.parametrize("end", [_suspend, _withdraw])
def test_it_ends_when_the_assistant_loses_an_approval(
    end: Any, secret: McpServerSecret
) -> None:
    application = assistant_application()
    exchanged = _exchange(player_token(application)[0], secret)

    end(application)

    assert find_api_token(exchanged.access_token) is None


def test_it_ends_when_the_account_is_not_active(secret: McpServerSecret) -> None:
    raw, stored = player_token()
    exchanged = _exchange(raw, secret)

    type(stored.user).objects.filter(pk=stored.user_id).update(is_active=False)

    assert find_api_token(exchanged.access_token) is None


@pytest.mark.parametrize("raw", ["", "made-up", "\x00", "\udce9"])
def test_an_unknown_api_token_is_not_found(raw: str) -> None:
    assert find_api_token(raw) is None


def test_a_players_token_is_no_api_token() -> None:
    assert find_api_token(player_token()[0]) is None


def test_the_record_of_a_removal_counts_the_players_tokens_only(
    secret: McpServerSecret,
) -> None:
    """API tokens that ended long ago stay until the daily cleanup, so a
    count with them would tell how often the assistant was used."""
    application = assistant_application()
    raw, stored = player_token(application, with_refresh=True)
    for _ in range(3):
        _exchange(raw, secret)

    # The access token and its refresh token.
    assert revoke_account_tokens(application, stored.user_id) == 2
    assert not AssistantApiToken.objects.exists()


# Holds


def _needs_mfa() -> Any:
    account = player_account()
    type(account).objects.filter(pk=account.pk).update(is_staff=True)
    account.refresh_from_db()
    return account


def _held(raw: str, secret: McpServerSecret) -> HoldReason:
    with pytest.raises(Held) as caught:
        _exchange(raw, secret)
    return caught.value.reason


def test_an_account_that_must_set_up_two_factor_is_held_until_it_does(
    secret: McpServerSecret,
) -> None:
    account = _needs_mfa()
    raw, _ = player_token(account=account)

    assert _held(raw, secret) is HoldReason.MFA
    assert not AssistantApiToken.objects.exists()

    enroll_totp(account)
    assert has_mfa(account)
    assert _exchange(raw, secret).expires_in == 60


def test_an_account_with_an_agreement_to_accept_is_held_until_it_does(
    settings: Any, secret: McpServerSecret
) -> None:
    raw, stored = player_token()
    _exchange(raw, secret)

    settings.PRIVACY_POLICY_VERSION += 1
    assert _held(raw, secret) is HoldReason.AGREEMENTS

    AgreementAcceptance.objects.create(
        account=stored.user,
        agreement="privacy_policy",
        version=settings.PRIVACY_POLICY_VERSION,
        accepted_at=timezone.now(),
    )
    assert _exchange(raw, secret).expires_in == 60


def test_two_factor_is_told_first(settings: Any, secret: McpServerSecret) -> None:
    account = _needs_mfa()
    raw, _ = player_token(account=account)
    settings.TERMS_OF_SERVICE_VERSION += 1

    assert _held(raw, secret) is HoldReason.MFA
    enroll_totp(account)
    assert _held(raw, secret) is HoldReason.AGREEMENTS


def test_a_held_token_counts_for_its_player(
    settings: Any, secret: McpServerSecret
) -> None:
    raw, stored = player_token()
    settings.PRIVACY_POLICY_VERSION += 1
    counted: list[int] = []

    with pytest.raises(Held):
        token_exchange.exchange(raw, secret, counted.append)

    assert counted == [stored.user_id]


# Between the first look and the lock


def test_a_secret_that_ended_meanwhile_gives_nothing(secret: McpServerSecret) -> None:
    raw, _ = player_token()

    with pytest.raises(BadServerSecret):
        token_exchange.exchange(
            raw, secret, lambda account_id: token_exchange.revoke_secrets()
        )

    assert not AssistantApiToken.objects.exists()


def test_a_token_that_ended_meanwhile_gives_nothing(secret: McpServerSecret) -> None:
    raw, stored = player_token()

    with pytest.raises(BadPlayerToken):
        token_exchange.exchange(raw, secret, lambda account_id: stored.revoke())

    assert not AssistantApiToken.objects.exists()


def test_a_token_that_expires_meanwhile_gives_nothing(
    secret: McpServerSecret, clock: dict[str, datetime]
) -> None:
    raw, _ = player_token(expires_in=timedelta(seconds=5))

    def wait(account_id: int) -> None:
        clock["now"] += timedelta(seconds=5)

    with pytest.raises(BadPlayerToken):
        token_exchange.exchange(raw, secret, wait)


# The daily cleanup


def test_the_cleanup_deletes_expired_rows_only(
    secret: McpServerSecret, clock: dict[str, datetime]
) -> None:
    _exchange(player_token()[0], secret)
    clock["now"] += timedelta(seconds=30)
    kept = _exchange(player_token()[0], secret)
    clock["now"] += timedelta(seconds=30)

    delete_expired_api_tokens()

    assert AssistantApiToken.objects.count() == 1
    assert find_api_token(kept.access_token) is not None


def test_the_cleanup_works_in_batches(
    secret: McpServerSecret,
    clock: dict[str, datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(token_exchange, "CLEANUP_BATCH", 2, raising=False)
    raw, _ = player_token()
    for _ in range(5):
        _exchange(raw, secret)
    clock["now"] += timedelta(seconds=60)

    with CaptureQueriesContext(connection) as queries:
        delete_expired_api_tokens()

    deletes = [q for q in queries.captured_queries if q["sql"].startswith("DELETE")]
    assert len(deletes) == 3
    assert not AssistantApiToken.objects.exists()
