"""The stored run of an Organizer's void of a results file (#761).

An ``organizer`` run names its batch and nothing else, as a moderator's
``batch`` run does, and the match admin names it apart from that one.
Made-up data only.
"""

from datetime import date
from typing import Any

import pytest
from django.contrib.admin import site
from django.db import IntegrityError, connection, transaction

from apps.accounts.models import User
from apps.events.models import Event
from apps.matches.admin import MatchAdmin
from apps.matches.models import BulkVoidRun, BulkVoidScope, Match, SubmissionBatch
from apps.matches.tests.results_file_builders import organizer_member
from apps.matches.tests.void_dispute_builders import event_match
from apps.players.models import Player

pytestmark = pytest.mark.django_db

REASON = "Made-up reason: the wrong file."


@pytest.fixture
def upload_batch() -> tuple[Event, User, SubmissionBatch]:
    event, member = organizer_member()
    batch = SubmissionBatch.objects.create(submitted_by_user=member, event=event)
    return event, member, batch


def test_an_organizer_run_names_its_batch(
    upload_batch: tuple[Event, User, SubmissionBatch],
) -> None:
    _event, member, batch = upload_batch

    run = BulkVoidRun.objects.create(
        scope=BulkVoidScope.ORGANIZER,
        submission_batch=batch,
        requested_by=member,
        reason=REASON,
    )

    stored = BulkVoidRun.objects.get(pk=run.pk)
    assert stored.scope == "organizer"
    assert stored.notice_match_ids == []


def test_the_release_before_this_one_can_still_insert_a_run(
    upload_batch: tuple[Event, User, SubmissionBatch],
) -> None:
    """Its INSERT leaves the new column out."""
    _event, member, batch = upload_batch
    columns = [
        str(field.column)
        for field in BulkVoidRun._meta.concrete_fields
        if field.name not in ("id", "notice_match_ids")
    ]
    copied = ", ".join(columns)
    run = BulkVoidRun.objects.create(
        scope=BulkVoidScope.BATCH,
        submission_batch=batch,
        requested_by=member,
        reason=REASON,
        notice_match_ids=[1],
    )

    with connection.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO matches_bulkvoidrun ({copied}) SELECT {copied} "  # noqa: S608 - column names from the model
            "FROM matches_bulkvoidrun WHERE id = %s RETURNING id",
            [run.pk],
        )
        [pk] = cursor.fetchone() or [None]

    assert BulkVoidRun.objects.get(pk=pk).notice_match_ids == []


@pytest.mark.parametrize("field", ["no batch", "a submitter", "a date"])
def test_an_organizer_run_names_nothing_else(
    upload_batch: tuple[Event, User, SubmissionBatch], field: str
) -> None:
    _event, member, batch = upload_batch
    fields: dict[str, Any] = {"submission_batch": batch}
    if field == "no batch":
        fields = {}
    elif field == "a submitter":
        fields["submitted_by_user"] = member
    else:
        fields["recorded_since"] = date(2026, 6, 1)

    with pytest.raises(IntegrityError, match="scope_fits_target"), transaction.atomic():
        BulkVoidRun.objects.create(
            scope=BulkVoidScope.ORGANIZER, requested_by=member, reason=REASON, **fields
        )


def test_the_match_admin_names_the_organizers_run(
    upload_batch: tuple[Event, User, SubmissionBatch], players: list[Player]
) -> None:
    event, member, batch = upload_batch
    match = event_match(event, players, member, submission_batch=batch)
    run = BulkVoidRun.objects.create(
        scope=BulkVoidScope.ORGANIZER,
        submission_batch=batch,
        requested_by=member,
        reason=REASON,
    )

    shown = MatchAdmin(Match, site).bulk_void_runs(match)

    assert shown == (
        f"Bulk void run {run.pk}, upload voided by its organizer, queued or "
        "running: 0 voided, 0 already voided, 0 refused"
    )
