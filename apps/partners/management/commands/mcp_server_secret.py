"""Make, replace, or revoke the secret of OPEN's MCP server (issue #945, ADR
0189, ``docs/runbook.md``). The rules are in ``apps.partners.token_exchange``.
"""

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.partners.token_exchange import (
    SECRET_OVERLAP,
    revoke_secrets,
    rotate_secret,
    secret_times,
)

_NONE = "No secret works. The MCP server cannot exchange a token."
_TIME = "%Y-%m-%d %H:%M:%S UTC"


class Command(BaseCommand):
    help = (
        "The secret OPEN's MCP server proves itself with. 'rotate' prints a new "
        "one once, and the one before works for one more hour. 'revoke' ends "
        "each at once, and every API token made with it. 'status' shows times only."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("action", choices=["status", "rotate", "revoke"])
        parser.add_argument(
            "--no-overlap",
            action="store_true",
            help="With rotate: end the secret before at once.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        action, no_overlap = options["action"], options["no_overlap"]
        if no_overlap and action != "rotate":
            raise CommandError("--no-overlap goes with rotate only.")
        if action == "rotate":
            self._rotate(overlap=not no_overlap)
        elif action == "revoke":
            ended = revoke_secrets()
            self.stdout.write(f"Secrets ended: {ended}")
            self.stdout.write(_NONE)
        else:
            self._status()

    def _rotate(self, *, overlap: bool) -> None:
        rotated = rotate_secret(overlap=overlap)
        self.stdout.write("The new secret. It is not shown again:")
        self.stdout.write(rotated.raw)
        hours = int(SECRET_OVERLAP.total_seconds() // 3600)
        self.stdout.write(
            f"The one before, if any, works for {hours} more hour."
            if overlap
            else "No other secret works."
        )
        if overlap and rotated.older_ended:
            self.stdout.write(
                "An older secret that still worked has ended now. If the MCP server "
                "still uses that one, give it the new one at once."
            )

    def _status(self) -> None:
        times = secret_times()
        if not times:
            self.stdout.write(_NONE)
        for created_at, ends_at in times:
            made = created_at.strftime(_TIME)
            self.stdout.write(
                f"Current, made {made}"
                if ends_at is None
                else f"Being replaced, made {made}, ends {ends_at.strftime(_TIME)}"
            )
