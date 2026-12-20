"""A Partner Application's per-match submission steps (#32, #72, #296).

The single endpoint (``submit_partner_match``) and the bulk endpoint
(``submit_partner_matches_bulk``) in ``apps/matches/api.py`` both check
and record each match here, and the bulk check
(``check_partner_matches_bulk``) checks each match here without
recording it, so all three keep one order (ADR 0085):

1. The Event by its OPEN Code. A malformed or unknown code is one
   ``unknown_event`` issue on ``<prefix>.event``, and nothing else is read.
   With no ``event`` (absent or null), a match with no Event (ADR 0128,
   #555), no Event is read.
2. The application's authority for that Event
   (``permissions.can_submit_for_event``), or with no Event its direct
   authority and, for a match that names a Club, that Club's grant (#556,
   ``permissions.can_submit_direct``). A refusal is
   ``MatchPermissionDenied``, before any Player, Club, or platform player
   link is read: resolution reveals whether a code exists. A Club that
   does not grant the application is refused here whether or not it
   exists, and a malformed code the same way.
3. The Players and Club (``resolve_submission``), with the application's
   platform player resolver, asked for only now.
4. ``record_submission`` in its own transaction, which runs every
   ``record_match()`` rule again.

``check_partner_submission`` is steps 1 to 3 and writes nothing;
``submit_partner_submission`` is all four. The bulk check
(``check_partner_bulk``) runs steps 1 to 3, then ``record_match()``'s
own checks without step 4. Every issue is located under the caller's
``prefix`` (``body`` for the single endpoint, ``body.matches.<index>``
for a bulk item).

``submit_partner_bulk`` runs a bulk request (#72, ADR 0091): each item
parsed on its own, then the four steps, each item recorded in its own
transaction (never all or nothing, ADR 0036), with one Submission Batch
created when the first item reaches step 4 and the batch's notices
scheduled once at the end.

``check_partner_bulk`` is the bulk check (#296, ADR 0092): the same body,
each item parsed, then steps 1 to 3, then ``record_match()``'s own
checks in its order (``submission_format.check_submission``, built from
the arguments ``record_submission`` passes, then
``services.check_would_record``, the duplicate lookups ``record_match()``
makes), with no lock and no write. An item that repeats the external ID
of an earlier item that passed (``UnrecordedMatches``) fails as the bulk request would fail it, but
names no code: no match exists yet. Every check runs in one read-only
transaction that is always rolled back (``_read_only``), so a check that
tried to write or take a row lock would fail instead. Postgres still
allows advisory locks there: the check takes none because it never
calls ``lock_draft`` or ``record_match()`` (a test scans its SQL).

No step reads payment status (hard rule 7).
"""

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from django.db import connection, transaction
from ninja.errors import ValidationError as NinjaValidationError
from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError

from apps.events.models import Event
from apps.matches.models import SubmissionBatch
from apps.matches.notices import schedule_batch_notices
from apps.matches.permissions import (
    MatchPermissionDenied,
    can_submit_direct,
    can_submit_for_event,
)
from apps.matches.services import (
    BATCH_REFUSED,
    DuplicateMatchError,
    MatchIssue,
    MatchValidationError,
    RecordedMatch,
    UnrecordedMatches,
    check_would_record,
)
from apps.matches.submission_format import (
    UNKNOWN_EVENT_MESSAGE,
    BulkCheckPassedOut,
    BulkSucceededOut,
    ExternalId,
    MatchSubmissionIn,
    PartnerBulkCheckOut,
    PartnerBulkSubmissionOut,
    PlatformPlayerResolver,
    ResolvedSubmission,
    SubmissionFailureOut,
    check_submission,
    located,
    record_submission,
    resolve_submission,
)
from apps.matches.workflow import settle_restated
from apps.public_ids.codes import CodeType, normalize
from config.api_errors import error_body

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
    submit for the Event, or with no Event may not submit directly, before
    ``resolver`` is asked for. A plain read: the direct authority is held
    under a lock only by ``record_match()`` (``hold_direct_authority``),
    so the bulk check stays read-only.
    """
    if submission.event is None:
        if not can_submit_direct(application, club=submission.club):
            raise MatchPermissionDenied
    elif not can_submit_for_event(
        application, _submission_event(submission.event, prefix)
    ):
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
    never a 500. Call it in its own transaction (the bulk endpoint's
    holds only the request's new batch row), never with other matches
    inside one outer ``transaction.atomic()``.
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
    ``record_partner_submission``.

    A duplicate that answers a hold ends it before the error goes on
    (``settle_restated``, #712).
    """
    resolved = check_partner_submission(
        application, submission, resolver=resolver, prefix=prefix
    )
    try:
        recorded = record_partner_submission(
            application,
            submission,
            resolved,
            prefix=prefix,
            submission_batch=submission_batch,
        )
    except DuplicateMatchError as error:
        settle_restated(error)
        raise
    return SubmittedPartnerMatch(resolved=resolved, recorded=recorded)


_EXTERNAL_ID = TypeAdapter(ExternalId)
# The errors a bulk item reports in ``failed``. Any other exception is a
# server error: the items before it stay recorded, and a retry of the
# whole request reports them as duplicates by external ID (or as too old,
# once more than 30 days have passed since they were played, ADR 0133).
_ITEM_ERRORS = (
    NinjaValidationError,
    MatchValidationError,
    MatchPermissionDenied,
    DuplicateMatchError,
)


def _item_prefix(index: int) -> str:
    return f"body.matches.{index}"


def _parsed(item: object, index: int) -> MatchSubmissionIn:
    """The item in the open submission format, or ninja's validation
    error with each location under the item's place in the body."""
    try:
        return MatchSubmissionIn.model_validate(item)
    except PydanticValidationError as error:
        raise NinjaValidationError(
            [
                {
                    "loc": ("body", "matches", index, *issue["loc"]),
                    "type": issue["type"],
                    "msg": issue["msg"],
                }
                for issue in error.errors(include_url=False)
            ]
        ) from None


def _readable_external_id(item: object) -> str | None:
    """The item's ``external_id`` when it passes the submission's own
    rules, else None, so a refused value is never echoed back."""
    if not isinstance(item, dict):
        return None
    try:
        value: str = _EXTERNAL_ID.validate_python(item.get("external_id"))
    except PydanticValidationError:
        return None
    return value


def _failure(external_id: str | None, error: Exception) -> SubmissionFailureOut:
    body = error_body(error)
    if body is None:  # pragma: no cover - _ITEM_ERRORS all have a body.
        raise TypeError(f"No error body for {type(error).__name__}.")
    # Built from dicts without the None fields, so an item with no
    # ``existing_code`` leaves the key out, as the single endpoint does.
    return SubmissionFailureOut.model_validate(
        {
            "external_id": external_id,
            "code": body.code,
            "message": body.message,
            "errors": [item.model_dump(exclude_none=True) for item in body.errors],
        }
    )


def submit_partner_bulk(
    application: "PartnerApplication",
    items: Sequence[Any],
    *,
    resolver: ResolverSource,
) -> PartnerBulkSubmissionOut:
    """Check and record each of ``items`` (at most
    ``submission_format.PARTNER_BULK_MAX``, which the request schema
    enforces), in order.

    Per item: parse it, then ``check_partner_submission`` and
    ``record_partner_submission``, located under ``body.matches.<index>``.
    A failure is reported with the single endpoint's error body and never
    stops the items after it. ``resolver`` serves every item: wrap it in
    ``shared_resolver`` so it is built once, after the first authority
    check that passes.

    The request's Submission Batch (the application as submitter, no
    Event, no Club, ``expected_size`` the number of items) is created in
    the transaction of the first match that records, so a request that
    records nothing leaves none. Its notices are scheduled once,
    after the last item, when it exists, also when an unexpected error
    ends the request after some matches were recorded. Never call this inside an outer
    ``transaction.atomic()``: each item needs its own transaction.
    """
    batch: SubmissionBatch | None = None
    succeeded: list[BulkSucceededOut] = []
    failed: list[SubmissionFailureOut] = []
    try:
        for index, item in enumerate(items):
            prefix = _item_prefix(index)
            external_id = _readable_external_id(item)
            try:
                submission = _parsed(item, index)
                resolved = check_partner_submission(
                    application, submission, resolver=resolver, prefix=prefix
                )
                # The batch is created in the transaction of the first match
                # that records, so a failure rolls it back with that match.
                # Django creates Postgres foreign keys DEFERRABLE INITIALLY
                # DEFERRED, so the insert's key share on the application row
                # is taken at commit, with the match's own, after every lock
                # ``record_match`` takes: the lock order is unchanged. A test
                # pins the deferred constraints.
                with transaction.atomic():
                    item_batch = batch or SubmissionBatch.objects.create(
                        submitted_by_application=application,
                        expected_size=len(items),
                    )
                    recorded = record_partner_submission(
                        application,
                        submission,
                        resolved,
                        prefix=prefix,
                        submission_batch=item_batch,
                    )
                batch = item_batch
            except _ITEM_ERRORS as error:
                # The item's own transaction rolled back, so the hold it
                # answers is ended in one of its own (#712).
                if isinstance(error, DuplicateMatchError):
                    settle_restated(error)
                failed.append(_failure(external_id, error))
                continue
            succeeded.append(
                BulkSucceededOut(
                    external_id=submission.external_id,
                    code=recorded.match.public_code,
                )
            )
    finally:
        # Also when an unexpected error ends the request: a batched match
        # gets no notice of its own, and a retry reports it as a
        # duplicate (or too old), so this is the only time its players are told.
        if batch is not None:
            schedule_batch_notices(batch.pk)
    return PartnerBulkSubmissionOut(succeeded=succeeded, failed=failed)


@contextmanager
def _read_only() -> Iterator[None]:
    """A block whose queries run in a read-only transaction, always
    rolled back.

    Postgres refuses any write in it, and any row lock (``FOR UPDATE``,
    ``FOR SHARE``). It does not refuse an advisory lock
    (``pg_advisory_xact_lock``): keep those out of the block's callers.
    The setting ends with the block's transaction or savepoint. The
    block is also always rolled back, so even a write the setting missed
    could never be kept. Nothing in it was written, so the rollback
    undoes nothing.
    """
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL transaction_read_only = on")
        try:
            yield
        finally:
            transaction.set_rollback(True)


def _check_item(
    application: "PartnerApplication",
    item: object,
    index: int,
    *,
    resolver: ResolverSource,
    unrecorded: UnrecordedMatches,
) -> str:
    """One bulk item checked as ``submit_partner_bulk`` records it, in its
    order, with no lock or write. Returns its external ID, or raises one
    of ``_ITEM_ERRORS``.

    An item that repeats the stored external ID of an earlier item that
    passed fails with the kind the bulk request gives, without
    ``existing_code``: that match is not recorded, so there is no code to
    name. One with another ID is another match, whatever its scores (#712).
    """
    prefix = _item_prefix(index)
    submission = _parsed(item, index)
    resolved = check_partner_submission(
        application, submission, resolver=resolver, prefix=prefix
    )
    try:
        draft = check_submission(
            submission, resolved, submitted_by_application=application
        )
    except MatchValidationError as error:
        raise located(error, prefix) from None
    # ``record_match()``'s own lookups. A failure names a code only under
    # ADR 0011.
    check_would_record(draft, application, unrecorded)
    unrecorded.add(draft)
    return submission.external_id


def check_partner_bulk(
    application: "PartnerApplication",
    items: Sequence[Any],
    *,
    resolver: ResolverSource,
) -> PartnerBulkCheckOut:
    """Check each of ``items`` as ``submit_partner_bulk`` would record it
    now, in order, and write nothing (#296, ADR 0092).

    Per item: parse it, ``check_partner_submission``, then
    ``record_match()``'s checks without its locks. A failure carries the
    bulk request's error body, located under ``body.matches.<index>``; a
    duplicate of a stored match names its code only when a submission
    would (``duplicate_error``). A repeat of an earlier item that passed
    fails without a code; a repeat of one that failed is checked on its
    own. A pass is advisory: the Ledger, the Organizer's authority, the
    platform links, and the players can change before the submission.

    Every check runs inside ``_read_only``, which refuses writes and row
    locks. Writes nothing: no row, no signal, no on_commit callback. It
    takes no advisory lock because it never calls ``lock_draft`` or
    ``record_match()``; the read-only setting would not stop one, so a
    test scans its SQL for them.
    """
    passed: list[BulkCheckPassedOut] = []
    failed: list[SubmissionFailureOut] = []
    unrecorded = UnrecordedMatches()
    with _read_only():
        for index, item in enumerate(items):
            try:
                external_id = _check_item(
                    application,
                    item,
                    index,
                    resolver=resolver,
                    unrecorded=unrecorded,
                )
            except _ITEM_ERRORS as error:
                failed.append(_failure(_readable_external_id(item), error))
                continue
            passed.append(BulkCheckPassedOut(external_id=external_id))
    return PartnerBulkCheckOut(passed=passed, failed=failed)
