"""Write the partner error code reference to `docs/partners/error-codes.md`,
or check it (#520).

The reference is rendered from `config/error_codes.py`, the one list of
every code a partner operation and the token endpoint can return. Like
`export_openapi_schema`, it writes the committed file under the
repository root whatever the working directory, and `--check` fails when
the file differs from what the code renders, byte for byte.
"""

from argparse import ArgumentParser
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from config.error_codes import REGENERATE, error_codes_path, render_error_codes


class Command(BaseCommand):
    help = "Write the partner error code reference, or check it."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "--output",
            type=Path,
            default=None,
            help="Where to write the reference (default: docs/partners/error-codes.md).",
        )
        parser.add_argument(
            "--check",
            action="store_true",
            help="Write nothing; fail when the file differs from the code.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        output: Path = options["output"] or error_codes_path()
        text = render_error_codes()
        name = _display_name(output)

        if options["check"]:
            if not output.is_file():
                raise CommandError(f"{name} is missing. Generate it with: {REGENERATE}")
            # Bytes, not text: reading text would fold CRLF into LF.
            if output.read_bytes() != text.encode("utf-8"):
                raise CommandError(
                    f"{name} is out of date. Regenerate it with: {REGENERATE}"
                )
            self.stdout.write(f"{name} is up to date.")
            return

        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8", newline="\n")
        self.stdout.write(f"Wrote {output}.")


def _display_name(path: Path) -> str:
    """The path relative to the repository root when it is under it."""
    try:
        return str(path.resolve().relative_to(Path(settings.BASE_DIR).resolve()))
    except ValueError:
        return str(path)
