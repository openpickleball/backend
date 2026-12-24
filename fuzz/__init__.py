"""Fuzz targets for the parsers that read outside input (#401).

``python -m fuzz`` runs them with Atheris (CONTRIBUTING.md, "Fuzzing").
This module imports nothing, so the command can check its arguments
before Django loads.
"""

from typing import Final

TARGET_NAMES: Final = ("codes", "email", "csv", "submission", "url")

# What Atheris watches to find input that reaches new code. A change to one
# of these files starts the Fuzz workflow (.github/workflows/fuzz.yml).
PARSER_MODULES: Final = (
    "apps.accounts.validators",
    "apps.matches.csv_format",
    "apps.matches.partner_submissions",
    "apps.matches.schemas",
    "apps.matches.services",
    "apps.matches.submission_format",
    "apps.outbound_http.addresses",
    "apps.outbound_http.client",
    "apps.public_ids.codes",
    "config.api_errors",
    "config.unicode_text",
)
