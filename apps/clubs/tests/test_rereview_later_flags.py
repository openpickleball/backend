"""Flags stored on an open Re-review that an added admin opened (#977).

``open_flag_rereviews`` stores the count once, with one Audit Event, and
opens nothing. Made-up data only.
"""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.audit.models import AuditAction, AuditEvent
from apps.clubs import rereviews
from apps.clubs.models import Organizer, OrganizerRereview, RereviewTrigger
from apps.clubs.rereviews import clear_rereview, open_flag_rereviews
from apps.clubs.review_emails import render_review_email, tell_moderators
from apps.clubs.tests.factories import verified_organizer
from apps.clubs.tests.review_email_builders import moderator, open_rereview_row
from apps.events.tests.factories import EventFactory
from apps.matches.models import FlagReason, FlagRule, MatchFlag
from apps.matches.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _flags(organizer: Organizer, count: int = 3) -> None:
    event = EventFactory.create(organizer=organizer)
    for _ in range(count):
        MatchFlag.objects.create(
            match=MatchFactory.create(event=event),
            reason=FlagReason.UNUSUAL_SUBMISSION,
            rule=FlagRule.LARGE_BATCH,
        )


def _events(action: str) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action))


def test_the_count_is_stored_once_with_one_event() -> None:
    organizer = verified_organizer()
    rereview = open_rereview_row(organizer, flag_count=None)
    opened_at = rereview.opened_at
    _flags(organizer)

    assert open_flag_rereviews() == 0
    _flags(organizer)
    assert open_flag_rereviews() == 0

    [stored] = OrganizerRereview.objects.all()
    assert stored.flag_count == 3
    assert stored.trigger == RereviewTrigger.ADMIN_ADDED
    assert stored.opened_at == opened_at
    [event] = _events(AuditAction.ORGANIZER_REREVIEW_FLAGS)
    assert event.actor_user_id is None
    assert event.target_object_id == str(rereview.pk)
    assert event.before is None
    assert event.after == {"organizer": organizer.public_code, "flag_count": 3}
    assert _events(AuditAction.ORGANIZER_REREVIEW_OPEN) == []


def test_later_flags_change_nothing_on_one_that_flags_opened() -> None:
    organizer = verified_organizer()
    rereview = open_rereview_row(organizer, flag_count=3)
    _flags(organizer, 5)

    assert open_flag_rereviews() == 0

    rereview.refresh_from_db()
    assert rereview.flag_count == 3
    assert _events(AuditAction.ORGANIZER_REREVIEW_FLAGS) == []


def test_a_clear_that_comes_first_discards_the_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The list was read, then a moderator cleared the re-review: the count
    starts again, so nothing is stored or opened."""
    organizer = verified_organizer()
    rereview = open_rereview_row(organizer, flag_count=None)
    _flags(organizer)
    actor = moderator()
    real = rereviews._open_one

    def cleared_first(*args: object) -> bool:
        assert clear_rereview(rereview, actor=actor, reason="Made-up reason.")
        return real(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(rereviews, "_open_one", cleared_first)

    assert open_flag_rereviews(timezone.now() + timedelta(minutes=1)) == 0

    [stored] = OrganizerRereview.objects.all()
    assert stored.flag_count is None
    assert _events(AuditAction.ORGANIZER_REREVIEW_FLAGS) == []


def test_each_telling_sets_the_times_it_covers() -> None:
    moderator()
    now = timezone.now()
    later = now + timedelta(minutes=15)
    both = open_rereview_row(flag_count=None)
    OrganizerRereview.objects.filter(pk=both.pk).update(flag_count=3)
    added = open_rereview_row(flag_count=None)
    flags = open_rereview_row(flag_count=3)

    assert tell_moderators(now) == 3
    OrganizerRereview.objects.filter(pk=added.pk).update(flag_count=3)
    assert tell_moderators(later) == 1

    for row in (both, added, flags):
        row.refresh_from_db()
        assert row.moderators_told_at == now
    assert both.flags_told_at == now
    assert added.flags_told_at == later
    assert flags.flags_told_at is None


@pytest.mark.parametrize(
    ("count", "words"),
    [(1, "1 unusual submission flag too."), (4, "4 unusual submission flags too.")],
)
def test_the_email_says_both_causes(count: int, words: str) -> None:
    message = render_review_email(
        "made-up@example.org",
        organizer_code="O-MADE",
        trigger=RereviewTrigger.ADMIN_ADDED,
        flag_count=count,
        opened_at=timezone.now(),
    )

    [(html, _kind)] = message.alternatives
    for text in (str(message.body), str(html)):
        assert f"an admin was added to it. Its matches now have {words}" in text
