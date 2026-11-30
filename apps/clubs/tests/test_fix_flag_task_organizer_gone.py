"""The flag count goes on when an Organizer is gone at the lock (#394).

``open_flag_rereviews`` lists the verified Organizers, then locks each in
its own transaction. An Organizer whose row is gone by then is skipped,
and the rest of the run goes on. Made-up data only.
"""

from datetime import datetime

import pytest

from apps.clubs import rereviews
from apps.clubs.models import Organizer, OrganizerRereview
from apps.clubs.tests.factories import verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import FlagReason, FlagRule, MatchFlag
from apps.matches.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _flags(organizer: Organizer) -> None:
    event = EventFactory.create(organizer=organizer)
    for _ in range(3):
        MatchFlag.objects.create(
            match=MatchFactory.create(event=event),
            reason=FlagReason.UNUSUAL_SUBMISSION,
            rule=FlagRule.FIRST_MATCHES,
        )


def test_a_missing_organizer_is_skipped_and_the_run_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gone = verified_organizer()
    kept = verified_organizer()
    _flags(gone)
    _flags(kept)
    real = rereviews.rereview_flag_count
    missing = Organizer.objects.order_by("-pk").values_list("pk", flat=True)[0] + 1000

    def count(organizer: Organizer, *, now: datetime) -> int:
        result = real(organizer, now=now)
        if organizer.pk == gone.pk:
            # As if the row was deleted after the list was read.
            organizer.pk = missing
        return result

    monkeypatch.setattr(rereviews, "rereview_flag_count", count)

    assert rereviews.open_flag_rereviews() == 1

    assert OrganizerRereview.objects.filter(organizer=kept).count() == 1
    assert not OrganizerRereview.objects.filter(organizer=gone).exists()
