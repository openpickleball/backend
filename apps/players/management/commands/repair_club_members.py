"""Repair what a release before Club members left in the stored Club
memberships (#884, ADR 0173, ADR 0174, ``docs/runbook.md``). The rules are in
``apps.players.memberships.repair_club_members``. Prints counts only.
"""

from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from apps.players.memberships import repair_club_members


class Command(BaseCommand):
    help = (
        "Run after a deploy that replaced a release from before Club members, "
        "and after a rollback to one. It removes the memberships of deleted "
        "players and hides the Clubs of players aged 13 to 17. Safe at any time."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--dry-run", action="store_true", help="Print the counts, change nothing."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        done = repair_club_members(dry_run=options["dry_run"])
        if options["dry_run"]:
            self.stdout.write("Dry run: nothing was changed.")
        self.stdout.write(f"Memberships removed: {done.removed}")
        self.stdout.write(
            f"Players aged 13 to 17 whose Clubs were hidden: {done.hidden}"
        )
