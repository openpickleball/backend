"""Wrong requests never use up the hourly limit on password changes (#976).

allauth counts ``change_password`` before it reads the input. With an hourly
limit there, someone with a stolen session who did not know the password
could send 20 empty or wrong requests, and the player's correct change was
refused for up to an hour. Only an accepted change now counts by the hour.
Made-up data only.
"""

import time
from types import SimpleNamespace
from typing import Any

import pytest
from allauth.core.internal import ratelimit

from apps.accounts.tests.headless import APP, BROWSER, NEW_PASSWORD, PASSWORD
from apps.accounts.tests.passkey_flows import signed_in, verified_account

pytestmark = pytest.mark.django_db

CHANGE_PATH = "account/password/change"


@pytest.mark.parametrize("base", [APP, BROWSER], ids=["app", "browser"])
@pytest.mark.parametrize(
    "sent",
    [{}, {"current_password": "made-up-guess", "new_password": NEW_PASSWORD}],
    ids=["junk", "wrong_password"],
)
def test_refused_changes_do_not_stop_the_players_own(
    base: str, sent: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    account = verified_account()
    stolen, player = signed_in(base, account), signed_in(base, account)
    later = 0

    def now() -> float:
        return time.time() + later

    clock: Any = SimpleNamespace(time=now, monotonic=time.monotonic, sleep=time.sleep)
    monkeypatch.setattr(ratelimit, "time", clock)
    for _ in range(25):
        # Spread out, so the limit per minute stops none of them.
        later += 61
        assert stolen.post(CHANGE_PATH, sent).status_code in (400, 429)
    later += 61

    right = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    response = player.post(CHANGE_PATH, right)

    assert response.status_code == 200, response.content
    account.refresh_from_db()
    assert account.check_password(NEW_PASSWORD)
