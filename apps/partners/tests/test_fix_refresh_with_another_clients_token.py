"""A refresh token means nothing in another client's hands (issue #942).

django-oauth-toolkit finds a refresh token by its value alone, and ends
the family of one already used before it checks whose it is. An AI
assistant needs no secret, so anyone who held a used refresh token of
another application could have ended a player's link to it. Only the
application a token was issued to may end its family. Made-up data only.
"""

from typing import Any

import pytest

from apps.partners.models import PartnerApplication
from apps.partners.tests.assistant_flow import (
    AccessToken,
    RefreshToken,
    exchange,
    live_tokens,
    refresh,
    stored_code,
)
from apps.partners.tests.factories import assistant_application, linking_application
from apps.partners.tests.linking_flow import basic_auth

pytestmark = pytest.mark.django_db

ISSUED = {"platform": "ratings:read", "assistant": "players:read"}


def _application(kind: str) -> PartnerApplication:
    if kind == "platform":
        return linking_application()
    return assistant_application()


def _signed(kind: str, application: PartnerApplication) -> dict[str, Any]:
    """What authenticates this kind of client, beside its client id."""
    if kind == "platform":
        return {"authorization": basic_auth(application.client_id)}
    return {}


def _rotated(kind: str, owner: PartnerApplication) -> tuple[str, dict[str, Any]]:
    """The refresh token the owner already used, and the tokens it got."""
    code, verifier = stored_code(owner, ISSUED[kind])
    first = exchange(owner, code, verifier, **_signed(kind, owner))
    assert first.status_code == 200, first.content
    used = first.json()["refresh_token"]
    second = refresh(owner, used, **_signed(kind, owner))
    assert second.status_code == 200, second.content
    return used, second.json()


@pytest.mark.parametrize("presenter", ["assistant", "platform"])
@pytest.mark.parametrize("owner", ["platform", "assistant"])
@pytest.mark.parametrize("sent", ["used", "live"])
def test_another_clients_refresh_token_is_refused_and_ends_nothing(
    presenter: str, owner: str, sent: str
) -> None:
    issued_to = _application(owner)
    used, live = _rotated(owner, issued_to)
    other = _application(presenter)

    response = refresh(
        other,
        used if sent == "used" else live["refresh_token"],
        **_signed(presenter, other),
    )

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"
    assert live_tokens(other) == 0
    # The owner's tokens still work: the access token, then a refresh.
    assert AccessToken.objects.get(application=issued_to).is_valid([ISSUED[owner]])
    again = refresh(issued_to, live["refresh_token"], **_signed(owner, issued_to))
    assert again.status_code == 200, again.content


@pytest.mark.parametrize("kind", ["platform", "assistant"])
def test_the_owners_replay_still_ends_the_family(kind: str) -> None:
    owner = _application(kind)
    used, live = _rotated(kind, owner)

    replay = refresh(owner, used, **_signed(kind, owner))

    assert (replay.status_code, replay.json()["error"]) == (400, "invalid_grant")
    assert live_tokens(owner) == 0
    assert not RefreshToken.objects.filter(revoked__isnull=True).exists()
    after = refresh(owner, live["refresh_token"], **_signed(kind, owner))
    assert (after.status_code, after.json()["error"]) == (400, "invalid_grant")
