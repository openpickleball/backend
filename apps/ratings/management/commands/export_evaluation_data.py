"""Write the private export for the evaluation of the ratings (#789, #862).

It writes ``matches.csv``, every match that counts, to a new directory, and
with ``--purpose score`` also ``window_counts.json``, the chain counts of one
window, and ``estimates.csv``, the players' own estimated ratings.
``apps.ratings.evaluation_export`` says what they hold, what they leave out,
and what refuses a run. Only the maintainer runs it, by
``docs/runbooks/evaluation-export.md``: the files are identifiable personal
data. Each run records one ``evaluation.export`` Audit Event.

The key of the ``S-`` codes is asked for with a hidden prompt, or read as one
line of standard input when that is not a terminal. It is never an argument.
The command prints counts only: never a code, a date, a path, or a hash.
"""

import datetime
import getpass
import sys
from argparse import ArgumentTypeError
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.ratings.evaluation_export import (
    EvaluationExportNotWritten,
    EvaluationExportRefused,
    Purpose,
    export_evaluation_data,
)


def _date(text: str) -> datetime.date:
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        raise ArgumentTypeError("must be a date, YYYY-MM-DD.") from None


def _moment(text: str) -> datetime.datetime:
    try:
        return datetime.datetime.fromisoformat(text)
    except ValueError:
        raise ArgumentTypeError(
            "must be a date and time with its UTC offset, ISO 8601."
        ) from None


def _read_key() -> str:
    if sys.stdin.isatty():
        return getpass.getpass("Key for the S- codes: ").strip()
    return sys.stdin.readline().strip()


class Command(BaseCommand):
    help = (
        "Write the counted matches for the evaluation of the ratings to a new "
        "directory, and record the export. An export for scoring also has the "
        "window's chain counts and the players' own estimated ratings. The "
        "files are personal data."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--run-by",
            type=int,
            required=True,
            help="The id of your active superuser Account.",
        )
        parser.add_argument(
            "--purpose",
            choices=[purpose.value for purpose in Purpose],
            required=True,
            help="What the export is for: the weekly count, a lock, or scoring.",
        )
        parser.add_argument(
            "--output-dir",
            type=Path,
            required=True,
            help=(
                "The directory to make. It must not exist, and must be in an "
                "existing directory outside every repository."
            ),
        )
        score = parser.add_argument_group("for --purpose score only")
        score.add_argument(
            "--window-start", type=_date, help="The window's first day, YYYY-MM-DD."
        )
        score.add_argument(
            "--stopping-date", type=_date, help="The window's last day, YYYY-MM-DD."
        )
        score.add_argument(
            "--expiry-run",
            type=_moment,
            action="append",
            default=[],
            help=(
                "When the daily expiry of disputes and holds ran, with its UTC "
                "offset. Give each run of the last 48 hours, failed ones too: "
                "the time of its 'received' line in the worker's runtime logs. "
                "The logs start at the last deployment, so a missing line does "
                "not mean that the job did not run. See "
                "docs/runbooks/evaluation-export.md."
            ),
        )
        score.add_argument(
            "--no-expiry-runs",
            action="store_true",
            help="The daily expiry did not run in the last 48 hours.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            counts = export_evaluation_data(
                run_by=options["run_by"],
                purpose=options["purpose"],
                output_dir=options["output_dir"],
                read_key=_read_key,
                window_start=options["window_start"],
                stopping_date=options["stopping_date"],
                expiry_runs=options["expiry_run"],
                no_expiry_runs=options["no_expiry_runs"],
            )
        except (EvaluationExportRefused, EvaluationExportNotWritten) as exc:
            raise CommandError(str(exc)) from None
        except Exception as exc:
            # Never the error's text, which can quote values or the path.
            raise CommandError(
                f"The export failed ({type(exc).__name__}). "
                "Check that no directory is left at the output path."
            ) from None
        self.stdout.write(f"Matches exported: {counts.matches}")
        self.stdout.write(f"Different players in them: {counts.players}")
        self.stdout.write(f"Counted matches left out: {counts.left_out}")
        if counts.estimates is not None:
            self.stdout.write(f"Estimated ratings exported: {counts.estimates}")
        if counts.chains is None:
            return
        chains = counts.chains
        self.stdout.write(f"Chains withheld: {sum(chains.withheld.values())}")
        self.stdout.write(f"Chains never confirmed: {sum(chains.unconfirmed.values())}")
        self.stdout.write(f"Chains corrected and counted: {chains.corrected}")
        self.stdout.write(
            f"Chains disputed and not counted: {sum(chains.disputed.values())}"
        )
        self.stdout.write(f"Matches overdue for the daily expiry: {chains.overdue}")
