"""Report what an application did in the local sandbox (#74, ADR 0114).

It runs only in a sandbox deployment, like ``sandbox_setup``, and reads
the activity record (``apps.sandbox.activity``) and the database. Each
line passes or is not yet done: matches the application submitted itself,
a 409 ``duplicate_match`` seen, the latest 429's wait ended by a request
at or after ``Retry-After`` with none early, and a new token after an
earlier one expired. The report is advisory: the partner holds the whole
stack, so it proves nothing to production (ADR 0114 defers ADR 0064's
gate). It always exits 0; an unknown ``client_id`` is a
``CommandError``.
"""

from argparse import ArgumentParser
from datetime import UTC, datetime
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Min
from django.utils import timezone
from oauth2_provider.models import get_access_token_model

from apps.matches.models import Match
from apps.partners.models import PartnerApplication
from apps.sandbox import activity
from apps.sandbox.checks import require_sandbox
from apps.sandbox.seed import EXTERNAL_ID_PREFIX

PASS = "[pass]"  # noqa: S105 - a label in the report
NOT_YET = "[not yet]"
ADVISORY = (
    "This report is advisory. The sandbox runs on your machine, so it proves "
    "nothing to production; moderators may read it with a production access "
    "request."
)


def _line(passed: bool, text: str) -> str:
    return f"{PASS if passed else NOT_YET} {text}"


def _refreshed(application: PartnerApplication, record: activity.Activity) -> bool:
    """Whether the application got a client credentials token after an
    earlier one of its tokens expired.

    The daily cleanup deletes expired tokens, so the first expiry is the
    earlier of the one in the record, which knows the tokens used on the
    partner API, and the one among the stored tokens. The new token may be
    one that was not used yet.
    """
    if record.refreshed:
        return True
    tokens = get_access_token_model().objects.filter(
        application=application, user__isnull=True
    )
    now = timezone.now()
    stored = tokens.filter(expires__lte=now).aggregate(first=Min("expires"))["first"]
    expiries = [] if stored is None else [stored]
    if record.first_expiry is not None:
        used = datetime.fromtimestamp(record.first_expiry, tz=UTC)
        if used <= now:
            expiries.append(used)
    return bool(expiries) and tokens.filter(created__gte=min(expiries)).exists()


class Command(BaseCommand):
    help = (
        "Print an advisory report of what an application did in the local "
        "partner sandbox. Runs only with OPEN_SANDBOX and DJANGO_DEBUG on."
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--client-id", required=True)

    def handle(self, *args: Any, **options: Any) -> None:
        require_sandbox("sandbox_check")
        client_id: str = options["client_id"]
        application = PartnerApplication.objects.filter(client_id=client_id).first()
        if application is None:
            raise CommandError("No application has that client_id in this sandbox.")
        record = activity.read(client_id)
        submitted = (
            # Each match once: a correction is a new row that keeps the
            # corrected match's external ID.
            Match.objects.filter(
                submitted_by_application=application, corrects__isnull=True
            )
            .exclude(external_id__startswith=EXTERNAL_ID_PREFIX)
            .count()
        )
        if record.throttled == 0:
            throttle = _line(False, "Handled a 429: no 429 seen yet.")
        elif record.early > 0:
            throttle = _line(
                False,
                f"Handled a 429: {record.throttled} seen; during the latest wait, "
                f"{record.early} requests came before Retry-After allowed them.",
            )
        elif not record.handled_latest_429:
            throttle = _line(
                False,
                f"Handled a 429: {record.throttled} seen; no request after the "
                "wait yet.",
            )
        else:
            throttle = _line(
                True,
                f"Handled a 429: {record.throttled} seen, and the request after "
                "the latest wait waited for Retry-After.",
            )
        lines = [
            f"Sandbox check for {client_id}",
            _line(
                submitted > 0,
                f"Submitted matches of its own: {submitted}.",
            ),
            _line(
                record.duplicates > 0,
                f"Saw a 409 duplicate_match: {record.duplicates}.",
            ),
            throttle,
            _line(
                _refreshed(application, record),
                "Got a new token after an earlier one expired.",
            ),
            ADVISORY,
        ]
        for line in lines:
            self.stdout.write(line)
