"""Get the stored Club memberships ready before Club members are first turned
on (#884, ADR 0173, ``docs/runbook.md``). The rules are in
``apps.players.memberships.prepare_club_members``. Prints counts only.
"""

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.players.memberships import ClubMembersOn, prepare_club_members


class Command(BaseCommand):
    help = (
        "Run just before CLUB_MEMBERS_ENABLED is turned on for the FIRST time, "
        "never after: it leaves each player only the membership of their home "
        "club, so it would remove Clubs that players joined on purpose. It "
        "also hides the Clubs of players aged 13 to 17. It refuses while the "
        "switch is on. If the switch was ever on, use --after-launch."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--dry-run", action="store_true", help="Print the counts, change nothing."
        )
        parser.add_argument(
            "--after-launch",
            action="store_true",
            help=(
                "Safe at any time, for after a rollback: only remove the "
                "memberships of deleted players, and hide the Clubs of players "
                "aged 13 to 17."
            ),
        )

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            done = prepare_club_members(
                after_launch=options["after_launch"], dry_run=options["dry_run"]
            )
        except ClubMembersOn as error:
            raise CommandError(str(error)) from None
        if options["dry_run"]:
            self.stdout.write("Dry run: nothing was changed.")
        self.stdout.write(f"Memberships removed: {done.removed}")
        self.stdout.write(f"Memberships added: {done.added}")
        self.stdout.write(
            f"Players aged 13 to 17 whose Clubs were hidden: {done.hidden}"
        )
