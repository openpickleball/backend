"""Player-facing messages say "gender", as the app does (issue #627).

The field stays ``gender_division`` and partner and admin text keep the
domain term; only what a player reads changes.
"""

import pytest

from apps.accounts.forms import _GENDER_DIVISION_MESSAGES as SIGNUP_MESSAGES
from apps.partners.scopes import CONSENT_DESCRIPTIONS, Scope
from apps.players.api import _MISSING_DETAIL_MESSAGES
from apps.players.models import SET_ONCE_MESSAGES, Player
from apps.players.services import GENDER_DIVISION_FROM_18_MESSAGE

PLAYER_MESSAGES = {
    "signup required": SIGNUP_MESSAGES["required"],
    "player create missing": _MISSING_DETAIL_MESSAGES["gender_division"],
    "model blank": Player._meta.get_field("gender_division").error_messages["blank"],
    "model null": Player._meta.get_field("gender_division").error_messages["null"],
    "set once": SET_ONCE_MESSAGES["gender_division"],
    "privacy from 18": GENDER_DIVISION_FROM_18_MESSAGE,
    "consent": CONSENT_DESCRIPTIONS[Scope.ELIGIBILITY_READ],
}


@pytest.mark.parametrize("message", PLAYER_MESSAGES.values(), ids=PLAYER_MESSAGES)
def test_a_player_facing_message_says_gender_not_division(message: str) -> None:
    assert "gender" in message
    assert "division" not in message


def test_the_messages_read_as_the_app_says_them() -> None:
    assert SIGNUP_MESSAGES["required"] == "Choose a gender."
    assert _MISSING_DETAIL_MESSAGES["gender_division"] == "Choose a gender."
    assert SET_ONCE_MESSAGES["gender_division"] == "Your gender can't be changed."
    assert GENDER_DIVISION_FROM_18_MESSAGE == (
        "Your gender can be shown to other players only from age 18."
    )
