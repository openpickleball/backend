"""The Re-review flag count leaves out first_matches flags (#394).

The maintainer's decision counts unusual submission flags. A
``first_matches`` flag marks each of a new Organizer's first matches
since verification, which the trial already holds (ADR 0049, ADR 0064):
it is a trial marker, not an unusual submission. So a newly verified
Organizer with many such flags gets no Re-review, and three flags of
another unusual rule still open one. Made-up data only.
"""

import pytest

from apps.clubs import tasks
from apps.clubs.models import Organizer, OrganizerRereview
from apps.clubs.tests.factories import verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import FlagReason, FlagRule, MatchFlag
from apps.matches.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _flags(organizer: Organizer, rule: str, count: int) -> None:
    event = EventFactory.create(organizer=organizer)
    for _ in range(count):
        MatchFlag.objects.create(
            match=MatchFactory.create(event=event),
            reason=FlagReason.UNUSUAL_SUBMISSION,
            rule=rule,
        )


def test_first_matches_flags_never_open_a_rereview() -> None:
    organizer = verified_organizer(trial=True)
    _flags(organizer, FlagRule.FIRST_MATCHES, 25)

    assert tasks.review_organizer_verifications() == 0

    assert not OrganizerRereview.objects.filter(organizer=organizer).exists()


def test_three_flags_of_another_unusual_rule_still_open_one() -> None:
    organizer = verified_organizer(trial=True)
    _flags(organizer, FlagRule.FIRST_MATCHES, 25)
    _flags(organizer, FlagRule.LARGE_BATCH, 3)

    assert tasks.review_organizer_verifications() == 1

    rereview = OrganizerRereview.objects.get(organizer=organizer)
    assert rereview.flag_count == 3
