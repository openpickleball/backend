"""Write a de-identified match dataset for engine work (#485).

It writes one new JSON file for one person, the recipient, who signed the
data use agreement, after a superuser approved it.
``apps.ratings.engine_dataset`` says what the file holds, what it leaves
out, and why a copy is still personal data. Each run makes a new dataset
with new random player codes and dates, and records one
``engine_dataset.export`` Audit Event with the day to delete the copy by.

It prints counts only: never a player, a code, a date, or the path. The
file is readable only by the user who ran the command. Encrypt it to the
recipient before it leaves the machine, then delete it.
"""

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.ratings.engine_dataset import (
    EngineDatasetNotWritten,
    EngineDatasetRefused,
    export_engine_dataset,
)


class Command(BaseCommand):
    help = (
        "Write a de-identified dataset of the counted matches for one "
        "approved recipient to a new file, and record the export."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--recipient",
            type=int,
            required=True,
            help="The id of the active Account the copy is for.",
        )
        parser.add_argument(
            "--approved-by",
            type=int,
            required=True,
            help="The id of the active superuser Account that approved it.",
        )
        parser.add_argument(
            "--output",
            type=Path,
            required=True,
            help=(
                "The file to write. It must not exist, and must be in an "
                "existing directory outside the repository."
            ),
        )

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            counts = export_engine_dataset(
                recipient=options["recipient"],
                approved_by=options["approved_by"],
                output=options["output"],
            )
        except (EngineDatasetRefused, EngineDatasetNotWritten) as exc:
            raise CommandError(str(exc)) from None
        except Exception as exc:
            # Never the error's text, which can quote values or the path.
            raise CommandError(
                f"The export failed ({type(exc).__name__}). "
                "Check that no file is left at the output path."
            ) from None
        self.stdout.write(f"Matches exported: {counts.matches}")
        self.stdout.write(
            f"Players in them, deleted Accounts not counted: {counts.live_players}"
        )
        self.stdout.write(f"Counted matches left out: {counts.left_out}")
