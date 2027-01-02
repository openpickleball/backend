"""What an Account deletion shows in the numbers of the Matches tab (#813, ADR
0165, OD8). Made-up data only."""

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from django.db.models import Model, QuerySet
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.audit.models import AuditEvent
from apps.clubs.tests.factories import OrganizerMemberFactory
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    BulkVoidRun,
    BulkVoidScope,
    FlagReason,
    FlagRule,
    MatchConfirmation,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    MatchVouch,
    ResultsFile,
    ResultsFileStatus,
    SubmissionBatch,
    Team,
    VoidDispute,
)
from apps.operations import registry
from apps.operations.collectors import LIVE_UPDATES_REFUSED, VIEW_MATCHES
from apps.operations.registry import floor
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.builders import saved_match

if TYPE_CHECKING:
    from apps.accounts.models import User

pytestmark = pytest.mark.django_db

DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
SINGLES = MatchFormat.SINGLES


def _numbers(now: datetime, noon: datetime) -> dict[str, dict[str, float]]:
    """Each number that needs the permission of the match list, by label. What
    counts a whole day or hour that ended is read for the one of ``noon``."""
    found: dict[str, dict[str, float]] = {}
    for one in registry.collectors():
        # The refusals of the engine are of the Ratings tab (#812).
        if LIVE_UPDATES_REFUSED in one.metrics or one.metrics[0].seen_by != (
            VIEW_MATCHES
        ):
            continue
        step = one.metrics[0].cadence.value
        for reading in one.read(floor(noon, step) if one.finished else now):
            found.setdefault(reading.metric, {})[reading.label] = reading.value
    return found


def _set_time(row: Model, **times: datetime) -> None:
    """As a raw write would: a ledger row refuses an update."""
    QuerySet(model=type(row)).filter(pk=row.pk).update(**times)


def _make_files_and_voids(account: "User", noon: datetime) -> None:
    """A results file and a bulk void of each outcome, all of one Account."""
    for status, error_code, finished_at in (
        (ResultsFileStatus.DONE, "", noon),
        (ResultsFileStatus.FAILED, "malformed", None),
    ):
        batch = SubmissionBatch.objects.create(
            submitted_by_user=account, event=EventFactory.create()
        )
        file = ResultsFile.objects.create(
            submission_batch=batch,
            status=status,
            error_code=error_code,
            processed_at=noon,
            report=[{"row": 1, "result": "recorded"}],
        )
        _set_time(file, created_at=noon - HOUR)
        BulkVoidRun.objects.create(
            scope=BulkVoidScope.ORGANIZER,
            submission_batch=batch,
            requested_by=account,
            created_at=noon - HOUR,
            finished_at=finished_at,
        )


def test_od8_an_account_deletion_moves_no_number_of_matches() -> None:
    """Up or down, in any label: the Ledger, the flags, the results files, and the
    bulk voids stay. So these numbers may be daily and hourly."""
    now = timezone.now()
    noon = floor(now, DAY) - DAY / 2
    player = PlayerFactory.create()
    account = player.account
    OrganizerMemberFactory.create(account=account)
    players = {Team.A: [player], Team.B: [PlayerFactory.create()]}
    counted, _ = saved_match(
        match_format=SINGLES, players=players, confirm=[(Team.A, 0), (Team.B, 0)]
    )
    disputed, _ = saved_match(
        match_format=SINGLES,
        players=players,
        dispute=[(Team.A, 0)],
        status=MatchStatus.DISPUTED,
    )
    pending, _ = saved_match(
        match_format=SINGLES, players=players, status=MatchStatus.PENDING
    )
    voided, _ = saved_match(
        match_format=SINGLES, players=players, status=MatchStatus.VOIDED
    )
    VoidDispute.objects.create(match=voided, player=player)
    hold = MatchFlag.objects.create(
        match=pending, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=disputed
    )
    MatchVouch.objects.create(flag=hold, match=pending, account=account)
    unusual = MatchFlag.objects.create(
        match=counted, reason=FlagReason.UNUSUAL_SUBMISSION, rule=FlagRule.SAME_SCORES
    )
    _make_files_and_voids(account, noon)
    for row in (counted, disputed, pending, voided):
        _set_time(row, created_at=noon)
    for other in (*MatchConfirmation.objects.all(), unusual, hold):
        _set_time(other, created_at=noon + HOUR / 2)
    later = now + HOUR / 2
    before = _numbers(later, noon)
    # Or the test would prove nothing about a number.
    assert [name for name, values in before.items() if not any(values.values())] == []
    assert len(before) == 19
    events = set(AuditEvent.objects.values_list("pk", flat=True))

    delete_account(account, actor=account)

    assert _numbers(later, noon) == before
    # "How matches ended" counts Audit Events (#814).
    new = AuditEvent.objects.exclude(pk__in=events).values_list("action", flat=True)
    assert "account.delete" in new
    assert [one for one in new if one.startswith(("match.", "dispute."))] == []
