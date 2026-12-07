"""Seed a local partner sandbox and print its credentials (#74, ADR 0114).

It runs only in a sandbox deployment (``OPEN_SANDBOX`` and DEBUG on) and
refuses anywhere else, writing nothing. It seeds the fixed, made-up data
set in ``apps.sandbox.seed`` once; on a seeded database it writes nothing
and prints the same summary. The client secret it prints is a published,
sandbox-only value, not a secret.
"""

from typing import Any

from django.core.management.base import BaseCommand

from apps.sandbox import seed
from apps.sandbox.checks import require_sandbox

_NOTES = {
    seed.PlayerKind.SHARED: "",
    seed.PlayerKind.UNDER_18: "(under 18: never shared with partners, 404)",
    seed.PlayerKind.NOT_SHARED: "(ratings not shared: lookup found false)",
}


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
        write(f"Organizer code: {summary.organizer_code}")
        write(f"Event code:     {summary.event_code}")
        write(f"Seeded matches: {summary.matches}")
        write("Players (platform player ID, OPEN Code, made-up name):")
        width = max(len(player.platform_player_id) for player in summary.players)
        for player in summary.players:
            note = _NOTES[player.kind]
            line = (
                f"  {player.platform_player_id.ljust(width)} "
                f"{player.player_code}  {player.name}"
            )
            write(f"{line}  {note}".rstrip())
