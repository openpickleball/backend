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
# A sandbox seeded before #597 has no Log in with OPEN approval, and its
# players cannot sign in.
_NO_LINKING = (
    "Log in with OPEN: not set up in this sandbox. Reset it with a newer "
    'image (docs/partners/sandbox.md, "Reset").'
)
# A sandbox seeded before #717 has no site for its cards.
_NO_CARD = (
    "Rating card: not set up in this sandbox. Reset it with a newer image "
    '(docs/partners/sandbox.md, "Reset").'
)


def _card_line(summary: seed.SandboxSummary) -> str:
    """How to get the seeded player's card. Never an address: one lasts an
    hour."""
    if not summary.card_origins:
        return _NO_CARD
    [code] = (
        player.player_code
        for player in summary.players
        if player.platform_player_id == seed.SANDBOX_CARD_PLAYER
    )
    if code is None:
        return f"Rating card:    {_DELETED}"
    return (
        f"Rating card:    POST {seed.SANDBOX_BASE_URL}/api/v1/rating-cards for "
        f"{code}, shown on {' '.join(summary.card_origins)}"
    )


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
        linking = bool(summary.linking_scopes)
        if linking:
            write(f"Authorize URL:  {seed.SANDBOX_APP_URL}/oauth/authorize/")
            write(f"Redirect URI:   {summary.redirect_uri}")
            write(f"Linking scopes: {' '.join(summary.linking_scopes)}")
            write(f"Player pass:    {seed.SANDBOX_PLAYER_PASSWORD}")
        else:
            write(_NO_LINKING)
        write(f"Organizer code: {summary.organizer_code}")
        write(f"Club code:      {summary.club_code}")
        write(f"Event code:     {summary.event_code}")
        write(f"Seeded matches: {summary.matches}")
        write(_card_line(summary))
        if linking:
            write(
                "Players (platform player ID, OPEN Code, sign-in email, made-up name):"
            )
        else:
            write("Players (platform player ID, OPEN Code, made-up name):")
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
            email = f"{player.email.ljust(email_width)}  " if linking else ""
            line = (
                f"  {player.platform_player_id.ljust(width)} "
                f"{code.ljust(code_width)}  {email}{player.name}"
            )
            write(f"{line}  {note}".rstrip())
