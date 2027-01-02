"""Every operation refuses a caller of the wrong kind with a 401 (#978).

The operations come from the live API, hidden ones included, so a new one is
tested as soon as it exists. An operation outside ``PUBLIC`` must take either
an Account's session or a partner token, and refuse the other, a signed-out
caller, and a session whose Account is no longer active.

Each request sends no body and made-up path values. A 401 therefore comes from
authentication, before the path and body are checked, which would be a 404 or
a 422. A partner token is sent both ways: the application's own, and one it
holds for a player who uses Log in with OPEN. An AI assistant's API token is in
``test_assistant_operations.py``. Made-up data only.
"""

import re
import secrets
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.partners.auth import PartnerAuth
from apps.partners.scopes import LINKING_SCOPES, Scope
from apps.partners.tests.assistant_flow import stored_tokens
from apps.partners.tests.factories import approved_application, linking_application
from apps.players.tests.factories import PlayerFactory
from config.auth import SessionAuth, SessionTokenAuth
from config.tests.endpoint_access import api_operations

pytestmark = pytest.mark.django_db

# The operations anyone may call. Each new one is a visible change here.
PUBLIC = frozenset(
    {
        "health_live",
        "health_ready",
        "status_ratings",
        "status_email",
        "status_webhooks",
        "get_network_status",
        "list_listed_organizers",
    }
)
UNAUTHORIZED = {
    "code": "unauthorized",
    "message": "Authentication required.",
    "errors": [],
}


OPERATIONS = api_operations()
PROTECTED = sorted(OPERATIONS.keys() - PUBLIC)


def _takes(operation_id: str, *auth: type) -> bool:
    return any(
        isinstance(callback, auth)
        for callback in OPERATIONS[operation_id].operation.auth_callbacks or ()
    )


PARTNER = [name for name in PROTECTED if _takes(name, PartnerAuth)]
# Every other one, so an operation with no auth at all is tested, and fails.
SESSION = [name for name in PROTECTED if name not in PARTNER]


def _call(client: Client, operation_id: str, headers: dict[str, str]) -> Any:
    found = OPERATIONS[operation_id]
    path = re.sub(r"{[^}]+}", "made-up", found.path)
    return client.generic(found.operation.methods[0], path, headers=headers)


def _assert_unauthorized(response: Any) -> None:
    assert (response.status_code, response.json()) == (401, UNAUTHORIZED)


@pytest.fixture
def signed_in() -> Client:
    """A browser session of an active Account with a Player."""
    client = Client()
    client.force_login(PlayerFactory.create().account)
    return client


@pytest.fixture
def bearer() -> dict[str, str]:
    """A live token of an approved application, with every scope."""
    raw = secrets.token_urlsafe(32)
    token = get_access_token_model()(
        application=approved_application(),
        scope=" ".join(Scope),
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return {"Authorization": f"Bearer {raw}"}


@pytest.fixture
def player_bearer() -> dict[str, str]:
    """A live Log in with OPEN token of a player, with every linking scope."""
    account = PlayerFactory.create().account
    scope = " ".join(sorted(LINKING_SCOPES))
    raw, _ = stored_tokens(linking_application(), scope, account)
    return {"Authorization": f"Bearer {raw}"}


def _session_token(client: Client) -> dict[str, str]:
    """The same session, sent as the app client sends it."""
    return {"X-Session-Token": str(client.session.session_key)}


def test_the_walk_finds_both_kinds_of_operation() -> None:
    assert "get_current_account" in SESSION
    assert "get_linked_player" in PARTNER
    assert OPERATIONS.keys() >= PUBLIC
    # _call sends an operation's only method.
    assert all(len(found.operation.methods) == 1 for found in OPERATIONS.values())


@pytest.mark.parametrize("operation_id", SESSION)
def test_a_session_operation_refuses_a_signed_out_caller(operation_id: str) -> None:
    _assert_unauthorized(_call(Client(), operation_id, {}))


@pytest.mark.parametrize("operation_id", SESSION)
def test_a_session_operation_refuses_a_partner_token(
    operation_id: str, bearer: dict[str, str], player_bearer: dict[str, str]
) -> None:
    _assert_unauthorized(_call(Client(), operation_id, bearer))
    _assert_unauthorized(_call(Client(), operation_id, player_bearer))


def test_the_player_token_is_accepted_where_it_should_be(
    player_bearer: dict[str, str],
) -> None:
    response = _call(Client(), "get_linked_player", player_bearer)

    assert response.status_code == 200


@pytest.mark.parametrize("operation_id", SESSION)
def test_a_session_operation_refuses_an_inactive_account(
    operation_id: str, signed_in: Client
) -> None:
    token = _session_token(signed_in)
    # While the Account is active the same requests get past authentication.
    assert _call(signed_in, operation_id, {}).status_code != 401
    if _takes(operation_id, SessionTokenAuth):
        assert _call(Client(), operation_id, token).status_code != 401

    get_user_model().objects.update(is_active=False)

    _assert_unauthorized(_call(signed_in, operation_id, {}))
    _assert_unauthorized(_call(Client(), operation_id, token))


@pytest.mark.parametrize("operation_id", PARTNER)
def test_a_partner_operation_refuses_a_caller_without_a_token(
    operation_id: str, bearer: dict[str, str]
) -> None:
    # With its token the same request gets past authentication.
    assert _call(Client(), operation_id, bearer).status_code != 401

    _assert_unauthorized(_call(Client(), operation_id, {}))


@pytest.mark.parametrize("operation_id", PARTNER)
def test_a_partner_operation_refuses_an_account_session(
    operation_id: str, signed_in: Client
) -> None:
    assert not _takes(operation_id, SessionAuth, SessionTokenAuth)

    _assert_unauthorized(_call(signed_in, operation_id, {}))
    _assert_unauthorized(_call(Client(), operation_id, _session_token(signed_in)))


@pytest.mark.parametrize("operation_id", sorted(PUBLIC))
def test_a_public_operation_answers_without_credentials(operation_id: str) -> None:
    # Some answer 503 when nothing is recorded yet.
    assert _call(Client(), operation_id, {}).status_code in {200, 503}
