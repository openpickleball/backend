"""Fill a local development database with made-up records (#41).

It runs only with DJANGO_DEBUG on. The seeding code imports factory_boy
and Faker, which are development dependencies, so it is imported only
after that check: this module stays importable in a production install,
where Django's command discovery loads it.

Every seeded Player's Account gets ``DEV_PASSWORD`` and a verified login
address, and the command prints the first ``DEV_LOGINS`` of them (#195).
``DEV_PASSWORD`` is a published, development-only value, not a secret:
it is only ever set on records this DEBUG-only command makes.

Every run also replaces the operations history with 13 months of made-up
numbers (#804, ``apps.devdata.operations``), for the staff Operations page.

``--insights empty|sparse|full`` makes one level of Insights data
(#727, ``apps.devdata.insights``) in place of the default set, for an
empty database. ``--seed N`` seeds Faker and factory_boy's shared random
generator, so two runs with one seed on empty databases on the same day
make the same records, apart from OPEN Codes, row ids, and secrets. On
the default path a seed also sets the ratings from one full replay after
the last match, as every Insights level does.
"""

from argparse import ArgumentParser
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

MIN_PLAYERS = 4
DEFAULT_PLAYERS = 20
# The password of every seeded Player's Account, printed with the logins.
DEV_PASSWORD = "open-dev-password"  # noqa: S105 - a published value, handle() refuses with DEBUG off
# How many logins the command prints.
DEV_LOGINS = 5
_DEV_DEPENDENCIES = ("factory", "faker")
INSIGHTS_LEVELS = ("empty", "sparse", "full")

if TYPE_CHECKING:
    from apps.devdata import insights
    from apps.devdata.seed import DevLogin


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
        "for the first Players. With --insights, make one level of "
        "Insights data instead, on an empty database; its ratings come "
        "from one full replay at the end. Either way, replace the "
        "operations history with made-up numbers. Runs only with "
        "DJANGO_DEBUG on."
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "--players",
            type=int,
            default=None,
            help=(
                f"How many Players to create (default {DEFAULT_PLAYERS}, "
                f"at least {MIN_PLAYERS}). Not with --insights."
            ),
        )
        parser.add_argument(
            "--insights",
            choices=INSIGHTS_LEVELS,
            default=None,
            help=(
                "Make Insights data for an empty database: empty (no "
                "matches), sparse (under most minimums), or full (past "
                "every launch chart's minimum)."
            ),
        )
        parser.add_argument(
            "--seed",
            type=int,
            default=None,
            help=(
                "Seed the random data, so a run on an empty database repeats. "
                "Without --insights, the ratings then come from one full "
                "replay at the end."
            ),
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if not settings.DEBUG:
            raise CommandError(
                "seed_dev_data runs only with DJANGO_DEBUG on. "
                "It writes made-up data for local development."
            )
        level: str | None = options["insights"]
        chosen: int | None = options["players"]
        if level is not None and chosen is not None:
            raise CommandError(
                "--players does not go with --insights: each level sets "
                "its own players."
            )
        players = DEFAULT_PLAYERS if chosen is None else chosen
        if players < MIN_PLAYERS:
            raise CommandError(
                f"--players must be at least {MIN_PLAYERS}, "
                "so a doubles match has enough players."
            )
        try:
            from factory.random import reseed_random

            from apps.devdata import insights, seed
        except ModuleNotFoundError as error:
            if not _is_dev_dependency(error.name):
                raise
            raise CommandError(
                "seed_dev_data needs the development dependencies "
                "(factory_boy and Faker). Run `uv sync` to install them."
            ) from error

        if options["seed"] is not None:
            # factory_boy carries no type hints.
            reseed_random(options["seed"])  # type: ignore[no-untyped-call]
        if level is not None:
            self._insights(
                insights.seed_insights(
                    level=insights.Level(level),
                    password=DEV_PASSWORD,
                    logins=DEV_LOGINS,
                )
            )
            return
        summary = seed.seed(
            players=players,
            password=DEV_PASSWORD,
            first_sequence=None if options["seed"] is None else 1,
            replay=options["seed"] is not None,
        )
        self.stdout.write(
            f"Added {summary.players} players, {summary.clubs} clubs, "
            f"{summary.organizers} verified organizers, {summary.events} "
            f"events, and {summary.matches} confirmed matches."
        )
        self._operations()
        self._logins(summary.logins)

    def _insights(self, summary: "insights.InsightsSummary") -> None:
        self.stdout.write(
            f"Added {summary.players} players ({summary.minors} aged 13 to 17, "
            f"{summary.opted_out} opted out, {summary.deleted} deleted), "
            f"{summary.clubs} clubs, {summary.organizers} verified organizers, "
            f"{summary.events} events, and {summary.counted} counted matches."
        )
        self.stdout.write(
            f"Not counted: {summary.pending} pending, {summary.disputed} "
            f"disputed, {summary.voided} voided, {summary.held} held."
        )
        self.stdout.write(
            "Ratings from one full replay: "
            f"{summary.established_singles} established in singles, "
            f"{summary.established_doubles} in doubles."
        )
        self._operations()
        self._logins(summary.logins)

    def _operations(self) -> None:
        # Imported here for the same reason as in handle(), after its check.
        from factory.random import randgen

        from apps.devdata.operations import seed_operations

        metrics = seed_operations(timezone.now(), randgen)
        self.stdout.write(
            f"Replaced the operations history with 13 months of made-up "
            f"numbers for {metrics} metrics."
        )

    def _logins(self, all_logins: "Sequence[DevLogin]") -> None:
        logins = all_logins[:DEV_LOGINS]
        if not logins:
            return
        width = max(len(login.email) for login in logins)
        self.stdout.write(f"Dev logins (password: {DEV_PASSWORD}):")
        for login in logins:
            self.stdout.write(f"  {login.email.ljust(width)}   {login.player_code}")
