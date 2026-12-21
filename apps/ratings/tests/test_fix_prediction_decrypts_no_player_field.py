"""A prediction decrypts no Player field (#261, ADR 0146).

The visibility check and the answer read only the code, the Account's
row id and whether it is active, and the privacy row. Loading whole
Players decrypted the names, birth year and month, and gender division
of every player in the request, hidden ones included, for nothing.
Made-up data only.
"""

from typing import Any

import pytest
from django.test import override_settings

from apps.encryption.keys import decrypt_text
from apps.matches.models import RatingFormat
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.test_match_prediction_api import (
    ask,
    live_state,
    signed_in,
    singles_params,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def decrypted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every value the encrypted fields decrypt, by call."""
    calls: list[str] = []

    def counting(value: Any) -> str:
        calls.append("decrypt")
        return decrypt_text(value)

    # The name the encrypted fields call in from_db_value.
    monkeypatch.setattr("apps.encryption.fields.decrypt_text", counting)
    return calls


@override_settings(MATCH_PREDICTIONS_ENABLED=True)
@pytest.mark.parametrize("hidden", [False, True], ids=["shown", "hidden"])
def test_no_encrypted_field_is_decrypted(decrypted: list[str], hidden: bool) -> None:
    me, rival = PlayerFactory.create(), PlayerFactory.create()
    live_state(me, RatingFormat.SINGLES)
    live_state(rival, RatingFormat.SINGLES)
    if hidden:
        rival.account.is_active = False
        rival.account.save(update_fields=["is_active"])
    client = signed_in(me.account)
    decrypted.clear()

    response = ask(client, **singles_params(me, rival))

    assert response.status_code == (404 if hidden else 200)
    assert decrypted == []
