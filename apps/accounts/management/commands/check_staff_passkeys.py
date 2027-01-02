"""Say who would lose the admin if it took only a passkey (issue #979, ADR
0158, ``docs/runbook.md``). The rules are in ``apps.accounts.staff_passkeys``.
Prints counts and Account ids only, never an email, a name, or the value of a
setting, and changes nothing.
"""

from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.staff_passkeys import StaffPasskeys, staff_passkeys


def _state(one: StaffPasskeys) -> str:
    if not one.passkeys:
        return "no passkey"
    count = "1 passkey" if one.passkeys == 1 else f"{one.passkeys} passkeys"
    return f"{count}, {'ready' if one.ready else 'never used'}"


class Command(BaseCommand):
    help = (
        "Run before you turn on ADMIN_REQUIRE_PASSKEY. It lists, by Account id, "
        "the active staff and superusers and how many passkeys each has, and "
        "fails when one has none or never used one. It changes nothing."
    )

    def handle(self, *args: Any, **options: Any) -> None:
        origin = "set" if settings.ADMIN_WEBAUTHN_ORIGIN else "not set"
        required = "on" if settings.ADMIN_REQUIRE_PASSKEY else "off"
        self.stdout.write(f"ADMIN_WEBAUTHN_ORIGIN: {origin}")
        self.stdout.write(f"ADMIN_REQUIRE_PASSKEY: {required}")
        found = staff_passkeys()
        waiting = [one for one in found if not one.ready]
        self.stdout.write(f"Active staff and superusers: {len(found)}")
        self.stdout.write(f"Ready: {len(found) - len(waiting)}")
        self.stdout.write(f"Not ready: {len(waiting)}")
        for one in found:
            self.stdout.write(f"Account {one.account_id}: {_state(one)}")
        problems = []
        if not any(one.is_staff for one in found):
            problems.append("There is no active staff Account to open the admin.")
        if waiting:
            problems.append(
                "Not everyone is ready for an admin that takes only a passkey."
            )
        if problems:
            raise CommandError(" ".join(problems))
