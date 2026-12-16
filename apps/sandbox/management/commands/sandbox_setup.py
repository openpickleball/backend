"""Seed a local partner sandbox and print its credentials (#74, ADR 0114).

It runs only in a sandbox deployment (``OPEN_SANDBOX`` and DEBUG on) and
refuses anywhere else, writing nothing. It seeds the fixed, made-up data
set in ``apps.sandbox.seed`` once; on a seeded database it writes nothing
and prints the same summary. The client secret and the player password
it prints are published, sandbox-only values, not secrets.
"""

from typing import Any

from django.core.management.base import BaseCommand

from apps.sandbox import seed
from apps.sandbox.checks import require_sandbox

_NOTES = {
    seed.PlayerKind.SHARED: "",
    seed.PlayerKind.AGED_13_TO_17: "(aged 13 to 17: shared like an adult)",
}
# A seeded player who deleted their Account has no link and no OPEN Code
# until the sandbox is reset.
_DELETED = "(Account deleted: reset to restore)"
_NO_CODE = "-"


class Command(BaseCommand):
    help = (
        "Seed the local partner sandbox with fixed, made-up data and print "
        "its credentials and OPEN Codes. Runs only with OPEN_SANDBOX and "
        "DJANGO_DEBUG on."
    )

    def handle(self, *args: Any, **options: Any) -> None:
        require_sandbox("sandbox_setup")
        summary = seed.seed()
        write = self.stdout.write
        if summary.created:
            write("Seeded the OPEN partner sandbox.")
        else:
            write("Already seeded the OPEN partner sandbox. Nothing was written.")
        write(f"Base URL:       {seed.SANDBOX_BASE_URL}")
        write(f"Token URL:      {seed.SANDBOX_BASE_URL}/oauth/token/")
        write(f"client_id:      {summary.client_id}")
        write(f"client_secret:  {seed.SANDBOX_CLIENT_SECRET}")
        write(f"Scopes:         {' '.join(summary.scopes)}")
        write(f"Authorize URL:  {seed.SANDBOX_APP_URL}/oauth/authorize/")
        write(f"Redirect URI:   {summary.redirect_uri}")
        write(f"Linking scopes: {' '.join(summary.linking_scopes)}")
        write(f"Player password: {seed.SANDBOX_PLAYER_PASSWORD}")
        write(f"Organizer code: {summary.organizer_code}")
        write(f"Club code:      {summary.club_code}")
        write(f"Event code:     {summary.event_code}")
        write(f"Seeded matches: {summary.matches}")
        write("Players (platform player ID, OPEN Code, sign-in email, made-up name):")
        width = max(len(player.platform_player_id) for player in summary.players)
        email_width = max(len(player.email) for player in summary.players)
        code_width = max(
            len(player.player_code or _NO_CODE) for player in summary.players
        )
        for player in summary.players:
            if player.player_code is None:
                code, note = _NO_CODE, _DELETED
            else:
                code, note = player.player_code, _NOTES[player.kind]
            line = (
                f"  {player.platform_player_id.ljust(width)} "
                f"{code.ljust(code_width)}  {player.email.ljust(email_width)}  "
                f"{player.name}"
            )
            write(f"{line}  {note}".rstrip())
