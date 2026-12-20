"""Fill a local development database with made-up records (#41).

It runs only with DJANGO_DEBUG on. The seeding code imports factory_boy
and Faker, which are development dependencies, so it is imported only
after that check: this module stays importable in a production install,
where Django's command discovery loads it.

Every seeded Player's Account gets ``DEV_PASSWORD`` and a verified login
address, and the command prints the first ``DEV_LOGINS`` of them (#195).
``DEV_PASSWORD`` is a published, development-only value, not a secret:
it is only ever set on records this DEBUG-only command makes.
"""

from argparse import ArgumentParser
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

MIN_PLAYERS = 4
DEFAULT_PLAYERS = 20
# The password of every seeded Player's Account, printed with the logins.
DEV_PASSWORD = "open-dev-password"  # noqa: S105 - a published value, handle() refuses with DEBUG off
# How many logins the command prints.
DEV_LOGINS = 5
_DEV_DEPENDENCIES = ("factory", "faker")


def _is_dev_dependency(name: str | None) -> bool:
    if name is None:
        return False
    return any(
        name == package or name.startswith(f"{package}.")
        for package in _DEV_DEPENDENCIES
    )


class Command(BaseCommand):
    help = (
        "Add made-up Clubs, verified Organizers, Events, Players, and "
        "confirmed Matches for local development, and print dev logins "
        "for the first Players. Runs only with DJANGO_DEBUG on."
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "--players",
            type=int,
            default=DEFAULT_PLAYERS,
            help=(
                f"How many Players to create (default {DEFAULT_PLAYERS}, "
                f"at least {MIN_PLAYERS})."
            ),
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if not settings.DEBUG:
            raise CommandError(
                "seed_dev_data runs only with DJANGO_DEBUG on. "
                "It writes made-up data for local development."
            )
        players: int = options["players"]
        if players < MIN_PLAYERS:
            raise CommandError(
                f"--players must be at least {MIN_PLAYERS}, "
                "so a doubles match has enough players."
            )
        try:
            from apps.devdata import seed
        except ModuleNotFoundError as error:
            if not _is_dev_dependency(error.name):
                raise
            raise CommandError(
                "seed_dev_data needs the development dependencies "
                "(factory_boy and Faker). Run `uv sync` to install them."
            ) from error

        summary = seed.seed(players=players, password=DEV_PASSWORD)
        self.stdout.write(
            f"Added {summary.players} players, {summary.clubs} clubs, "
            f"{summary.organizers} verified organizers, {summary.events} "
            f"events, and {summary.matches} confirmed matches."
        )
        logins = summary.logins[:DEV_LOGINS]
        width = max(len(login.email) for login in logins)
        self.stdout.write(f"Dev logins (password: {DEV_PASSWORD}):")
        for login in logins:
            self.stdout.write(f"  {login.email.ljust(width)}   {login.player_code}")
