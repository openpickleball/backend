"""A setup rerun after a seeded player deleted their Account (#597).

Seeded players can sign in now, so one can delete their Account, which
deletes their platform player links. A rerun of ``sandbox_setup`` must
still succeed, or the compose file's ``setup`` fails and nothing else
starts. The player's line says the Account is gone until a reset.
"""

from collections.abc import Iterator
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import override_settings

from apps.accounts.deletion import delete_account
from apps.sandbox import seed

pytestmark = [pytest.mark.django_db, pytest.mark.match_age_limit]

SANDBOX = {"OPEN_SANDBOX": True, "DEBUG": True}
DELETED = "sandbox-player-3"


def _setup() -> str:
    out = StringIO()
    call_command("sandbox_setup", stdout=out)
    return out.getvalue()


@pytest.fixture
def sandbox() -> Iterator[None]:
    with override_settings(**SANDBOX):
        yield


def test_a_rerun_after_a_player_deleted_their_account_succeeds(
    sandbox: None,
) -> None:
    first = _setup()
    spec = next(s for s in seed.SANDBOX_PLAYERS if s.platform_player_id == DELETED)
    account = get_user_model().objects.get_by_natural_key(spec.email)
    delete_account(account, actor=account)

    again = _setup()

    line = next(line for line in again.splitlines() if f"{DELETED} " in line)
    assert spec.email in line
    assert f"{spec.first_name} {spec.last_name}" in line
    assert "(Account deleted: reset to restore)" in line
    before = next(line for line in first.splitlines() if f"{DELETED} " in line)
    code = before.split()[1]
    assert code not in line
    # Every other player's line is unchanged.
    others = [
        line
        for line in first.splitlines()[1:]
        if line.startswith("  sandbox-player-") and f"{DELETED} " not in line
    ]
    assert all(line in again.splitlines() for line in others)
