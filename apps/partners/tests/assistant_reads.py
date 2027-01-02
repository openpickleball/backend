"""Helpers for the operations that take an AI assistant's API token (issue
#946): a real token, a read with it, and each listed operation's path.
Made-up data only.
"""

from typing import TYPE_CHECKING, Any, Final

from django.test import Client

from apps.partners.tests.exchange_flow import player_token
from apps.partners.token_exchange import exchange, live_secret, rotate_secret

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

    from apps.partners.models import PartnerApplication

V1: Final = "/api/v1"
# Each listed operation's path, for a player's OPEN Code. Written out, so a
# new one is a visible change here too.
PATHS: Final = {
    "search_players": V1 + "/players/search?q=sam",
    "get_player": V1 + "/players/{code}",
    "get_player_ratings": V1 + "/players/{code}/ratings",
    "list_player_rating_history": V1 + "/players/{code}/rating-history",
    "list_player_matches": V1 + "/players/{code}/matches",
    "list_my_memberships": V1 + "/me/clubs",
    "get_my_player_code": V1 + "/me/player-code",
}
MY_CODE: Final = PATHS["get_my_player_code"]
UNAUTHORIZED: Final = {
    "code": "unauthorized",
    "message": "Authentication required.",
    "errors": [],
}


def api_token_for(raw_player_token: str) -> str:
    """The API token that the exchange gives for a player's token."""
    secret = live_secret(rotate_secret().raw)
    assert secret is not None
    return exchange(raw_player_token, secret, lambda account_id: None).access_token


def api_token(
    account: "_User | None" = None, application: "PartnerApplication | None" = None
) -> str:
    """An API token for ``account``'s player, from a new player's token."""
    return api_token_for(player_token(application, account)[0])


def bearer(raw: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {raw}"}


def read(path: str, raw: str) -> Any:
    """A GET with an API token and no session, as the MCP server sends it."""
    return Client().get(path, headers=bearer(raw))


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def assert_refused(response: Any) -> None:
    """The app's own 401, with no challenge and no reason."""
    assert (response.status_code, response.json()) == (401, UNAUTHORIZED)
    assert "WWW-Authenticate" not in response
