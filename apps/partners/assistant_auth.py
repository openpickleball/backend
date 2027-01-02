"""The API token of an AI assistant on a fixed list of reads (issue #946, ADR
0159, ADR 0192). Security-sensitive (CLAUDE.md, hard rule 8).

OPEN's own MCP server trades a player's token for an API token
(``apps.partners.token_exchange``) and reads with it here, as that player.

- ``ASSISTANT_OPERATIONS`` is the whole list: ``GET`` operations only. Each
  passes ``auth=assistant_read_auth`` and one
  ``apps.partners.throttles.AppOrAssistantThrottle``.
  ``check_assistant_operations`` raises when the operations that take the
  token are not exactly these, or one could write, or one is a partner
  operation. Then the API does not load: ``manage.py check`` fails, and a
  server answers every request with a 500 and never becomes ready. A change to the list is a reviewed change, and a test
  names it again.
- The app's session comes first. A request that has both is the session's, in
  its limits too, and a session that is held gets its 403: a token never
  rescues it.
- The view gets the Account itself, as from a session, so every privacy rule
  runs unchanged. It learns only that the request is an assistant's
  (``apps.partners.auth.is_assistant_request``), and there is no session:
  never read ``auth_session`` in a listed view.
- A token is read only through ``find_api_token``, which checks again all that
  the token came from. It does not check the app's holds: the exchange does,
  so a hold that starts later counts from the next exchange, at most 60
  seconds away.
- Every refusal is the app's own 401, whatever the reason, with no challenge.
  The assistant's own token gets it too: it is good for the MCP server only.
  Refused ones count in ``Kind.API_TOKENS``.
"""

from typing import TYPE_CHECKING, Any, Final, cast

from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest
from ninja import NinjaAPI
from ninja.security.http import HttpAuthBase

from apps.partners.auth import PartnerAuth, bearer_token, mark_assistant_request
from apps.partners.token_exchange import find_api_token
from config import security_counts
from config.auth import account_auth
from config.security_counts import Kind

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

# What an AI assistant may read, by operation id. ``list_my_memberships`` is
# the player's own Clubs, not the ones somebody manages (``list_my_clubs``).
ASSISTANT_OPERATIONS: Final = frozenset(
    {
        "get_my_player_code",
        "get_player",
        "get_player_ratings",
        "list_my_memberships",
        "list_player_matches",
        "list_player_rating_history",
        "search_players",
    }
)


class AssistantApiAuth(HttpAuthBase):
    """A live API token of OPEN's MCP server, on a ``GET``.

    Not ninja's ``HttpBearer``, which logs part of the header with DEBUG on.
    """

    openapi_scheme = "bearer"
    openapi_description = (
        "OPEN's MCP server only. A token of at most 60 seconds that the server "
        "gets for a player's AI assistant. Partners use PartnerAuth."
    )

    def __call__(self, request: HttpRequest) -> "_User | None":
        raw = bearer_token(request)
        # No token is no refused token, so it is not counted.
        if raw is None or request.method != "GET":
            return None
        found = find_api_token(raw)
        if found is None:
            security_counts.note(Kind.API_TOKENS)
            return None
        account = cast("_User", found.player_token.user)
        request.user = account
        mark_assistant_request(request)
        return account


assistant_read_auth: Final[list[Any]] = [*account_auth, AssistantApiAuth()]


def check_assistant_operations(target: NinjaAPI) -> None:
    """Raise ``ImproperlyConfigured`` unless the operations of ``target`` that
    take an API token are exactly ``ASSISTANT_OPERATIONS``, each a ``GET`` and
    none for partners. ``config.api`` runs it once every router is mounted."""
    found = []
    for bound_router in target._get_bound_routers():
        for path_view in bound_router.path_operations.values():
            for operation in path_view.operations:
                auth = operation.auth_callbacks
                if not any(isinstance(one, AssistantApiAuth) for one in auth):
                    continue
                name = str(operation.operation_id)
                found.append(name)
                if operation.methods != ["GET"]:
                    raise ImproperlyConfigured(
                        f"{name} takes an AI assistant's API token, so it must be"
                        " a GET and nothing else."
                    )
                if any(isinstance(one, PartnerAuth) for one in auth):
                    raise ImproperlyConfigured(
                        f"{name} takes an AI assistant's API token, so it cannot"
                        " take PartnerAuth too."
                    )
    # Lists, so a second operation with a listed name shows.
    expected = sorted(ASSISTANT_OPERATIONS)
    if sorted(found) != expected:
        raise ImproperlyConfigured(
            "The operations that take an AI assistant's API token are"
            f" {sorted(found)}, and ASSISTANT_OPERATIONS is {expected}."
        )
