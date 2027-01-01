"""``manage.py check_staff_passkeys``: who would lose the admin if it took only
a passkey (issue #979, ADR 0158).

It names active staff and superusers by Account id only, changes nothing, and
fails when anyone is not ready. Made-up data only.
"""

from io import StringIO
from typing import TYPE_CHECKING, Any

import pytest
from allauth.mfa.models import Authenticator
from django.core.management import CommandError, call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.tests.admin import verified_account
from apps.accounts.tests.factories import enroll_totp
from apps.accounts.tests.headless import APP
from apps.accounts.tests.passkey_flows import (
    ADMIN_ORIGIN,
    AUTHENTICATE_PATH,
    LOGIN_PATH,
    REAUTHENTICATE_PATH,
    added,
    new_passkey,
    ready_for,
    send_passkey,
    stored_passkey,
    use_passkey_settings,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _settings(settings: Any) -> None:
    use_passkey_settings(settings)
    settings.ADMIN_WEBAUTHN_ORIGIN = ADMIN_ORIGIN


def _run() -> tuple[str, str]:
    """What the command printed, and the error it ended with or nothing."""
    out = StringIO()
    try:
        call_command("check_staff_passkeys", stdout=out)
    except CommandError as error:
        return out.getvalue(), str(error)
    return out.getvalue(), ""


def _use(account: "_User", path: str = LOGIN_PATH) -> None:
    """Take the passkey step at ``path`` with a new passkey of ``account``."""
    passkey = stored_passkey(account)
    session = ready_for(APP, account, passkey, path)
    # A reauthentication starts from a passkey login, which is a use too.
    Authenticator.objects.filter(user_id=account.pk).update(last_used_at=None)
    assert send_passkey(session, path, passkey).status_code == 200


def test_it_passes_when_everyone_has_used_a_passkey() -> None:
    _use(verified_account(is_staff=True))
    _use(verified_account(is_staff=True, is_superuser=True))

    out, error = _run()

    assert error == ""
    assert "Active staff and superusers: 2" in out
    assert "Ready: 2" in out
    assert "Not ready: 0" in out


@pytest.mark.parametrize("path", [LOGIN_PATH, AUTHENTICATE_PATH, REAUTHENTICATE_PATH])
def test_each_passkey_step_counts_as_a_use(path: str) -> None:
    _use(verified_account(is_staff=True), path)

    assert _run()[1] == ""


@pytest.mark.parametrize("power", ["is_staff", "is_superuser"])
def test_it_names_who_has_no_passkey(power: str) -> None:
    _use(verified_account(is_staff=True))
    account = verified_account(**{power: True})
    enroll_totp(account)

    out, error = _run()

    assert error
    assert f"Account {account.pk}: no passkey" in out
    assert "Ready: 1" in out
    assert "Not ready: 1" in out


def test_a_passkey_that_was_never_used_is_not_ready() -> None:
    """Adding one proves nothing about signing in with it."""
    account = verified_account(is_staff=True)
    added(APP, account, new_passkey())

    out, error = _run()

    assert error
    assert f"Account {account.pk}: 1 passkey, never used" in out


def test_one_used_passkey_of_two_is_enough() -> None:
    account = verified_account(is_staff=True)
    _use(account)
    stored_passkey(account)

    assert _run()[1] == ""


def test_it_shows_how_many_passkeys_each_person_has() -> None:
    """Ready or not, so each person can compare it with their own list: a
    passkey somebody else added stays trusted."""
    one, two, unused = (verified_account(is_staff=True) for _ in range(3))
    without = verified_account(is_superuser=True)
    enroll_totp(without)
    _use(one)
    _use(two)
    stored_passkey(two)
    enroll_totp(two)
    stored_passkey(unused)
    stored_passkey(unused)

    lines = [line for line in _run()[0].splitlines() if line.startswith("Account ")]

    assert lines == [
        f"Account {one.pk}: 1 passkey, ready",
        f"Account {two.pk}: 2 passkeys, ready",
        f"Account {unused.pk}: 2 passkeys, never used",
        f"Account {without.pk}: no passkey",
    ]


def test_only_active_staff_and_superusers_count() -> None:
    _use(verified_account(is_staff=True))
    player = verified_account()
    inactive = verified_account(is_staff=True, is_active=False)

    out, error = _run()

    assert error == ""
    assert f"Account {player.pk}:" not in out
    assert f"Account {inactive.pk}:" not in out


def test_it_fails_with_nobody_to_open_the_admin() -> None:
    """Also a superuser without staff status: the admin refuses one."""
    assert "no active staff" in _run()[1]

    _use(verified_account(is_superuser=True))

    assert "no active staff" in _run()[1]


def test_it_says_both_when_nobody_is_staff_and_someone_is_not_ready() -> None:
    verified_account(is_superuser=True)

    error = _run()[1]

    assert "no active staff" in error
    assert "Not everyone is ready" in error


def test_it_shows_no_personal_data() -> None:
    ready, no_passkey, unused = (verified_account(is_staff=True) for _ in range(3))
    _use(ready)
    stored_passkey(unused)

    shown = " ".join(_run())

    for account in (ready, no_passkey, unused):
        assert account.email not in shown
    assert "@" not in shown


@pytest.mark.parametrize(
    ("origin", "required", "first", "second"),
    [
        ("", False, "not set", "off"),
        (ADMIN_ORIGIN, False, "set", "off"),
        (ADMIN_ORIGIN, True, "set", "on"),
    ],
)
def test_it_says_how_the_settings_are(
    settings: Any, origin: str, required: bool, first: str, second: str
) -> None:
    settings.ADMIN_WEBAUTHN_ORIGIN = origin
    settings.ADMIN_REQUIRE_PASSKEY = required

    lines = _run()[0].splitlines()

    assert f"ADMIN_WEBAUTHN_ORIGIN: {first}" in lines
    assert f"ADMIN_REQUIRE_PASSKEY: {second}" in lines
    assert ADMIN_ORIGIN not in "".join(lines)


def test_it_only_reads() -> None:
    verified_account(is_staff=True)

    with CaptureQueriesContext(
        connection,
    ) as queries:
        _run()

    assert queries.captured_queries
    assert all(query["sql"].startswith("SELECT") for query in queries.captured_queries)
