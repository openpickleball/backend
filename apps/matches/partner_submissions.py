"""A Partner Application's per-match submission steps (#32, #72).

The single endpoint (``submit_partner_match``) and the bulk endpoint
(``submit_partner_matches_bulk``) in ``apps/matches/api.py`` both check
and record each match here, so they keep one order (ADR 0085):

1. The Event by its OPEN Code. A malformed or unknown code is one
   ``unknown_event`` issue on ``<prefix>.event``, and nothing else is read.
2. The application's authority for that Event
   (``permissions.can_submit_for_event``). A refusal is
   ``MatchPermissionDenied``, before any Player, Club, or platform player
   link is read: resolution reveals whether a code exists.
3. The Players and Club (``resolve_submission``), with the application's
   platform player resolver, asked for only now.
4. ``record_submission`` in its own transaction, which runs every
   ``record_match()`` rule again.

``check_partner_submission`` is steps 1 to 3 and writes nothing;
``submit_partner_submission`` is all four. A later dry run (#296) can
call the check alone. Every issue is located under the caller's
``prefix`` (``body`` for the single endpoint, ``body.matches.<index>``
for a bulk item).

No step reads payment status (hard rule 7).
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.db import transaction

from apps.events.models import Event
from apps.matches.models import SubmissionBatch
from apps.matches.permissions import MatchPermissionDenied, can_submit_for_event
from apps.matches.services import (
    BATCH_REFUSED,
    MatchIssue,
    MatchValidationError,
    RecordedMatch,
)
from apps.matches.submission_format import (
    UNKNOWN_EVENT_MESSAGE,
    MatchSubmissionIn,
    PlatformPlayerResolver,
    ResolvedSubmission,
    located,
    record_submission,
    resolve_submission,
)
from apps.public_ids.codes import CodeType, normalize

if TYPE_CHECKING:
    from apps.partners.models import PartnerApplication

# Gives the application's platform player resolver. Called only after the
# authority check, so a refused submission never builds or uses one.
ResolverSource = Callable[[], PlatformPlayerResolver]


@dataclass(frozen=True)
class SubmittedPartnerMatch:
    """What ``submit_partner_submission`` found and recorded."""

    resolved: ResolvedSubmission
    recorded: RecordedMatch


def shared_resolver(source: ResolverSource) -> ResolverSource:
    """``source``, asked at most once: one resolver serves every item of a
    bulk request, built only when the first item passes its authority
    check."""
    made: list[PlatformPlayerResolver] = []

    def resolver() -> PlatformPlayerResolver:
        if not made:
            made.append(source())
        return made[0]

    return resolver


def _submission_event(code: str, prefix: str) -> Event:
    """The Event a submission names, or one ``unknown_event`` issue.

    A malformed code and an unknown one get the same issue. Nothing else
    in the submission is read first.
    """
    canonical = normalize(code, CodeType.EVENT)
    event = (
        Event.objects.filter(public_code=canonical).first()
        if canonical is not None
        else None
    )
    if event is None:
        raise MatchValidationError(
            [MatchIssue(f"{prefix}.event", "unknown_event", UNKNOWN_EVENT_MESSAGE)]
        )
    return event


def check_partner_submission(
    application: "PartnerApplication",
    submission: MatchSubmissionIn,
    *,
    resolver: ResolverSource,
    prefix: str,
) -> ResolvedSubmission:
    """Steps 1 to 3: the Event, the application's authority for it, then
    the Players and Club. Writes nothing.

    Raises ``MatchValidationError`` with each issue under ``prefix``, or
    ``MatchPermissionDenied`` (fixed text) when the application may not
    submit for the Event, before ``resolver`` is asked for.
    """
    event = _submission_event(submission.event, prefix)
    if not can_submit_for_event(application, event):
        raise MatchPermissionDenied
    try:
        return resolve_submission(submission, resolve_platform_player=resolver())
    except MatchValidationError as error:
        raise located(error, prefix) from None


def record_partner_submission(
    application: "PartnerApplication",
    submission: MatchSubmissionIn,
    resolved: ResolvedSubmission,
    *,
    prefix: str,
    submission_batch: SubmissionBatch | None = None,
) -> RecordedMatch:
    """Step 4: ``record_submission`` in its own transaction.

    Raises what ``record_match()`` raises, with each validation issue
    under ``prefix``. A batch ``record_match()`` refuses (``BATCH_REFUSED``,
    which the bulk endpoint's batch never is) is ``MatchPermissionDenied``,
    never a 500. Never call it inside an outer ``transaction.atomic()``.
    """
    try:
        with transaction.atomic():
            return record_submission(
                submission,
                resolved,
                submitted_by_application=application,
                submission_batch=submission_batch,
            )
    except MatchValidationError as error:
        raise located(error, prefix) from None
    except ValueError as error:
        if str(error) != BATCH_REFUSED:
            raise
        raise MatchPermissionDenied from None


def submit_partner_submission(
    application: "PartnerApplication",
    submission: MatchSubmissionIn,
    *,
    resolver: ResolverSource,
    prefix: str,
    submission_batch: SubmissionBatch | None = None,
) -> SubmittedPartnerMatch:
    """All four steps for one match: ``check_partner_submission``, then
    ``record_partner_submission``."""
    resolved = check_partner_submission(
        application, submission, resolver=resolver, prefix=prefix
    )
    recorded = record_partner_submission(
        application,
        submission,
        resolved,
        prefix=prefix,
        submission_batch=submission_batch,
    )
    return SubmittedPartnerMatch(resolved=resolved, recorded=recorded)
