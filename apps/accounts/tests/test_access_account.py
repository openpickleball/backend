"""An Account reads, accepts for, and deletes only itself (#978).

Made-up data only.
"""

from typing import TYPE_CHECKING

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.accounts.models import AgreementAcceptance
from apps.accounts.tests.admin import verified_account
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

ME = "/api/v1/accounts/me"
AGREEMENTS = f"{ME}/agreements"


def _client(account: "_User") -> Client:
    client = Client()
    client.force_login(account)
    return client


def test_each_account_reads_its_own_address() -> None:
    accounts = [UserFactory.create(), UserFactory.create()]

    answers = [_client(account).get(ME).json() for account in accounts]

    assert answers == [{"email": account.email} for account in accounts]


@pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])
def test_deleting_an_account_leaves_every_other_one(base: str) -> None:
    mine, theirs = verified_account(), verified_account()
    PlayerFactory.create(account=mine)
    their_player = PlayerFactory.create(account=theirs)
    their_client = _client(theirs)
    accounts, players = get_user_model().objects, Player.objects
    before = (
        accounts.values().get(pk=theirs.pk),
        players.values().get(pk=their_player.pk),
    )
    session = HeadlessSession(base)
    assert session.login(mine.email).status_code == 200
    assert session.reauthenticate().status_code == 200

    response = session.client.delete(ME, headers=session._headers())

    assert response.status_code == 204
    assert not accounts.filter(pk=mine.pk).exists()
    assert before == (
        accounts.values().get(pk=theirs.pk),
        players.values().get(pk=their_player.pk),
    )
    assert their_client.get(ME).json() == {"email": theirs.email}


def _pending(account: "_User") -> list[bool]:
    response = _client(account).get(AGREEMENTS)
    assert response.status_code == 200
    return [item["pending"] for item in response.json()["agreements"]]


def test_another_accounts_acceptance_does_not_count() -> None:
    accepted = UserFactory.create()
    held = UserFactory.create(agreements=False)

    assert _pending(accepted) == [False, False]
    assert _pending(held) == [True, True]


def test_accepting_leaves_another_held_account_held() -> None:
    mine, theirs = (UserFactory.create(agreements=False) for _ in range(2))

    response = _client(mine).post(
        AGREEMENTS,
        {"accepted_terms": True, "accepted_privacy": True},
        content_type="application/json",
    )

    assert response.status_code == 200
    assert _pending(mine) == [False, False]
    assert _pending(theirs) == [True, True]
    assert not AgreementAcceptance.objects.filter(account=theirs).exists()
