"""Two refreshes of one refresh token at the same moment (issue #676).

Both requests pass django-oauth-toolkit's refresh token check before
either locks the token row: a barrier inside that check holds each
request until the other has passed it too. One request must get a new
token pair and the other 400 ``invalid_grant``, never a 500, and the
loser must not end the family: the winner's new refresh token keeps
working. A refresh token sent again after the refresh finished still
ends the family. Each request runs in its own thread and transaction.
Made-up data only.
"""

import threading
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from oauth2_provider.oauth2_validators import OAuth2Validator

from apps.accounts import sessions
from apps.partners import linking
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import linking_application
from apps.partners.tests.linking_flow import player_tokens, refresh
from apps.players import services as player_services
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db(transaction=True)

TIMEOUT = 10.0


@pytest.fixture(autouse=True)
def no_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit Events are append-only, so a test that commits must record
    none: the flush after it could not remove them."""
    for module in (linking, player_services, sessions):
        monkeypatch.setattr(module, "record_event", lambda **kwargs: None)


@pytest.fixture
def application() -> PartnerApplication:
    cache.clear()
    return linking_application()


@pytest.fixture
def tokens(application: PartnerApplication) -> dict[str, Any]:
    return player_tokens(application, PlayerFactory.create().account)


def _overlapping_refreshes(
    application: PartnerApplication, refresh_token: str
) -> list[Any]:
    """Two refreshes of ``refresh_token``, each in its own thread, both
    past django-oauth-toolkit's check before either goes on. Their
    responses; fails on any exception in a thread."""
    barrier = threading.Barrier(2, timeout=TIMEOUT)
    original = OAuth2Validator.validate_refresh_token

    def checked_then_wait(self: Any, *args: Any, **kwargs: Any) -> Any:
        result = original(self, *args, **kwargs)
        barrier.wait()
        return result

    responses: list[Any] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            responses.append(refresh(application, refresh_token))
        except BaseException as error:  # reported below
            errors.append(error)
        finally:
            connection.close()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(OAuth2Validator, "validate_refresh_token", checked_then_wait)
        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(TIMEOUT * 2)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert len(responses) == 2
    return responses


def _winner_and_loser(responses: list[Any]) -> tuple[Any, Any]:
    ordered = sorted(responses, key=lambda response: response.status_code)
    assert [response.status_code for response in ordered] == [200, 400], [
        response.content for response in ordered
    ]
    return ordered[0], ordered[1]


def test_overlapping_refreshes_give_one_token_and_one_invalid_grant(
    application: PartnerApplication, tokens: dict[str, Any]
) -> None:
    responses = _overlapping_refreshes(application, tokens["refresh_token"])

    winner, loser = _winner_and_loser(responses)
    assert winner.json()["refresh_token"] != tokens["refresh_token"]
    assert loser.json()["error"] == "invalid_grant"


def test_the_winners_refresh_token_still_works_after_the_overlap(
    application: PartnerApplication, tokens: dict[str, Any]
) -> None:
    winner, _ = _winner_and_loser(
        _overlapping_refreshes(application, tokens["refresh_token"])
    )

    response = refresh(application, winner.json()["refresh_token"])

    assert response.status_code == 200, response.content
    assert response.json()["refresh_token"] != winner.json()["refresh_token"]


def test_replaying_the_token_after_the_overlap_still_ends_the_family(
    application: PartnerApplication, tokens: dict[str, Any]
) -> None:
    winner, _ = _winner_and_loser(
        _overlapping_refreshes(application, tokens["refresh_token"])
    )

    replay = refresh(application, tokens["refresh_token"])
    assert replay.status_code == 400, replay.content
    assert replay.json()["error"] == "invalid_grant"

    after = refresh(application, winner.json()["refresh_token"])
    assert after.status_code == 400, after.content
    assert after.json()["error"] == "invalid_grant"
