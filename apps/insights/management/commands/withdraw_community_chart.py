"""Take a wrong or unsafe community chart out of the answer (#722, ADR 0153).

CS21: the chart's stored values are deleted, and it stays out until its next
release (weekly, monthly, or, for a prediction chart, after enough new
matches). Ship the fix before then, or the same chart comes back
(``docs/runbook.md``). The output is fixed text and shows no value.
"""

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.insights.community import withdraw_chart
from apps.insights.disclosure import CommunityChart


class Command(BaseCommand):
    help = (
        "Delete a wrong or unsafe community chart from its release. It stays "
        "out of the answer until its next release."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("chart", choices=[chart.value for chart in CommunityChart])

    def handle(self, *args: Any, **options: Any) -> None:
        if not withdraw_chart(CommunityChart(options["chart"])):
            raise CommandError("No release has that chart.")
        self.stdout.write(
            "Chart withdrawn. It stays out of the answer until its next release."
        )
