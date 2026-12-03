"""A bulk request that fails with an unexpected error still schedules the
notices of the matches it already recorded (#72 review). Made-up data
only.

A batched match gets no notice of its own (``insert_draft`` leaves it to
the batch), and a retry reports the recorded matches as duplicates, so
the batch's notices must be scheduled even when a later item raises.
"""

from typing import Any

import pytest
from django.db import OperationalError

from apps.matches import partner_submissions
from apps.matches.models import Match, SubmissionBatch
from apps.matches.partner_submissions import shared_resolver, submit_partner_bulk
from apps.matches.submission_format import no_platform_mapping
from apps.matches.tests.test_partner_api import _scene

pytestmark = pytest.mark.django_db


def test_notices_are_scheduled_when_a_later_item_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scene = _scene()
    real = partner_submissions.record_partner_submission
    calls: list[int] = []

    def record_then_fail(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 2:
            raise OperationalError("made-up database failure")
        return real(*args, **kwargs)

    scheduled: list[int] = []
    monkeypatch.setattr(
        partner_submissions, "record_partner_submission", record_then_fail
    )
    monkeypatch.setattr(partner_submissions, "schedule_batch_notices", scheduled.append)
    items = [
        scene.payload(),
        scene.payload(
            team_a=[{"code": scene.players[2].public_code}],
            team_b=[{"code": scene.players[3].public_code}],
        ),
    ]

    with pytest.raises(OperationalError):
        submit_partner_bulk(
            scene.application,
            items,
            resolver=shared_resolver(lambda: no_platform_mapping),
        )

    batch = SubmissionBatch.objects.get()
    assert Match.objects.filter(submission_batch=batch).count() == 1
    assert scheduled == [batch.pk]
