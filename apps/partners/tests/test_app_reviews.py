"""The daily count that opens an app review (#560, ADR 0128).

An application with direct authority whose direct matches carry
``PARTNER_REVIEW_FLAG_COUNT`` unusual submission flags gets one open
review. The count leaves out ``first_matches`` flags, and flags from
before the window, the current direct approval, or the last close. Flags
on Event matches, on another application's matches, and on players'
reports never count. Made-up data only.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.db import DatabaseError
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import FlagReason, FlagRule, Match, MatchFlag
from apps.matches.tests.factories import (
    MatchFactory,
    direct_application,
    void_for_test,
)
from apps.partners import reviews
from apps.partners.models import ApplicationReview, PartnerApplication, ReviewCloseRule
from apps.partners.reviews import (
    ReviewOpenFailed,
    open_flag_reviews,
    review_flag_count,
)
from apps.partners.scopes import ScopeSet

pytestmark = pytest.mark.django_db

NAME = "Made-up Person Name"
NOW = datetime(2026, 12, 1, 4, 25, tzinfo=UTC)


def _match(application: PartnerApplication, **kwargs: Any) -> Match:
    match: Match = MatchFactory.create(
        direct=True, submitted_by_application=application, **kwargs
    )
    return match


def _flag(
    match: Match,
    rule: FlagRule = FlagRule.DAILY_VOLUME,
    *,
    at: datetime | None = None,
) -> None:
    flag = MatchFlag.objects.create(
        match=match, reason=FlagReason.UNUSUAL_SUBMISSION, rule=rule
    )
    if at is not None:
        MatchFlag.objects.filter(pk=flag.pk).update(created_at=at)


def _flags(
    application: PartnerApplication, count: int, *, at: datetime | None = None
) -> None:
    """``count`` flagged direct matches of ``application``."""
    for _ in range(count):
        _flag(_match(application), at=at)


def _approved_at(application: PartnerApplication, at: datetime) -> PartnerApplication:
    PartnerApplication.objects.filter(pk=application.pk).update(direct_approved_at=at)
    application.refresh_from_db()
    return application


def _write(application: PartnerApplication, **values: Any) -> None:
    PartnerApplication.objects.filter(pk=application.pk).update(**values)


def _opens() -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(action=AuditAction.APPLICATION_REVIEW_OPEN).order_by(
            "pk"
        )
    )


# The threshold


def test_two_flags_open_none_and_the_third_opens_one() -> None:
    application = direct_application(name=NAME)
    _flags(application, 2)

    assert open_flag_reviews() == 0
    assert not ApplicationReview.objects.exists()

    _flags(application, 1)
    assert open_flag_reviews() == 1

    review = ApplicationReview.objects.get()
    assert review.application_id == application.pk
    assert review.flag_count == 3
    assert review.is_open
    assert review.close_rule == ""


def test_an_open_records_one_event_with_the_client_id_and_no_actor() -> None:
    application = direct_application(name=NAME)
    _flags(application, 3)

    open_flag_reviews()

    [event] = _opens()
    review = ApplicationReview.objects.get()
    assert event.actor_user_id is None
    assert event.actor_application_id is None
    assert event.target_object_id == str(review.pk)
    assert event.before is None
    assert event.after == {"application": application.client_id, "flag_count": 3}


def test_the_threshold_comes_from_the_setting(settings: Any) -> None:
    settings.PARTNER_REVIEW_FLAG_COUNT = 5
    application = direct_application()
    _flags(application, 4)

    assert open_flag_reviews() == 0

    _flags(application, 1)
    assert open_flag_reviews() == 1


def test_an_application_in_or_out_of_its_trial_gets_one() -> None:
    for trial in (True, False):
        _flags(direct_application(trial=trial), 3)

    assert open_flag_reviews() == 2


def test_a_second_run_opens_nothing_more() -> None:
    _flags(direct_application(), 3)

    assert open_flag_reviews() == 1
    assert open_flag_reviews() == 0

    assert ApplicationReview.objects.count() == 1
    assert len(_opens()) == 1


# Which flags count


def test_each_flag_on_one_match_counts() -> None:
    application = direct_application()
    match = _match(application)
    _flag(match, FlagRule.LARGE_BATCH)
    _flag(match, FlagRule.PLAYER_DAILY_MATCHES)

    assert review_flag_count(application, now=timezone.now()) == 2


def test_a_flag_on_a_voided_match_counts() -> None:
    application = direct_application()
    match = _match(application)
    _flag(match)
    void_for_test(match)

    assert review_flag_count(application, now=timezone.now()) == 1


def test_first_matches_flags_do_not_count() -> None:
    application = direct_application()
    _flags(application, 2)
    _flag(_match(application), FlagRule.FIRST_MATCHES)

    assert review_flag_count(application, now=timezone.now()) == 2
    assert open_flag_reviews() == 0


def test_a_possible_duplicate_flag_does_not_count() -> None:
    application = direct_application()
    _flags(application, 2)
    MatchFlag.objects.create(
        match=_match(application),
        reason=FlagReason.POSSIBLE_DUPLICATE,
        duplicate_of=_match(application),
    )

    assert review_flag_count(application, now=timezone.now()) == 2


def test_flags_on_its_event_matches_do_not_count() -> None:
    application = direct_application()
    event = EventFactory.create(organizer=verified_organizer())
    for _ in range(3):
        _flag(
            MatchFactory.create(
                by_application=True, submitted_by_application=application, event=event
            )
        )

    assert review_flag_count(application, now=timezone.now()) == 0
    assert open_flag_reviews() == 0


def test_another_applications_flags_do_not_count() -> None:
    application = direct_application()
    other = direct_application()
    _flags(application, 2)
    _flags(other, 3)

    assert open_flag_reviews() == 1

    assert ApplicationReview.objects.get().application_id == other.pk


def test_flags_on_players_reports_do_not_count() -> None:
    owner = UserFactory.create()
    application = direct_application(user=owner)
    for _ in range(3):
        _flag(MatchFactory.create(submitted_by_user=owner))

    assert review_flag_count(application, now=timezone.now()) == 0
    assert open_flag_reviews() == 0


# Since when


def test_the_window_edge_counts_and_a_moment_before_does_not(settings: Any) -> None:
    settings.ORGANIZER_REVIEW_WINDOW_DAYS = 10
    application = _approved_at(direct_application(), NOW - timedelta(days=400))
    edge = NOW - timedelta(days=10)
    _flags(application, 1, at=edge)
    _flags(application, 1, at=edge - timedelta(microseconds=1))

    assert review_flag_count(application, now=NOW) == 1


def test_a_flag_made_after_now_does_not_count() -> None:
    application = _approved_at(direct_application(), NOW - timedelta(days=5))
    _flags(application, 1, at=NOW)
    _flags(application, 1, at=NOW + timedelta(microseconds=1))

    assert review_flag_count(application, now=NOW) == 1


def test_flags_before_the_current_direct_approval_do_not_count() -> None:
    approved = NOW - timedelta(days=5)
    application = _approved_at(direct_application(), approved)
    _flags(application, 3, at=approved - timedelta(microseconds=1))
    _flags(application, 1, at=approved)

    assert review_flag_count(application, now=NOW) == 1
    assert open_flag_reviews(now=NOW) == 0


def test_flags_before_the_last_close_do_not_count() -> None:
    application = _approved_at(direct_application(), NOW - timedelta(days=50))
    for days in (30, 20):
        ApplicationReview.objects.create(
            application=application,
            flag_count=3,
            closed_at=NOW - timedelta(days=days),
            close_rule=ReviewCloseRule.MODERATOR,
        )
    _flags(application, 3, at=NOW - timedelta(days=25))
    _flags(application, 2, at=NOW - timedelta(days=20))

    assert review_flag_count(application, now=NOW) == 2
    assert open_flag_reviews(now=NOW) == 0

    _flags(application, 1, at=NOW - timedelta(days=1))
    assert open_flag_reviews(now=NOW) == 1


def test_another_applications_close_does_not_move_the_count() -> None:
    application = direct_application()
    _flags(application, 3)
    ApplicationReview.objects.create(
        application=direct_application(),
        flag_count=3,
        closed_at=timezone.now(),
        close_rule=ReviewCloseRule.MODERATOR,
    )

    assert open_flag_reviews() == 1


# Which applications


@pytest.mark.parametrize(
    "values",
    [
        pytest.param({"suspended_at": NOW}, id="suspended"),
        pytest.param(
            {"direct_approved_at": None, "direct_approved_by": None}, id="withdrawn"
        ),
        pytest.param(
            {
                "revoked_at": NOW,
                "approved_at": None,
                "approved_by": None,
                "scope_set": ScopeSet.NONE,
            },
            id="revoked",
        ),
        pytest.param({"is_sandbox": True}, id="sandbox"),
        pytest.param({"scope_set": ScopeSet.READ_ONLY}, id="read only"),
    ],
)
def test_an_application_without_direct_authority_gets_none(
    values: dict[str, Any],
) -> None:
    application = direct_application()
    _flags(application, 3)
    _write(application, **values)

    assert open_flag_reviews() == 0
    assert not ApplicationReview.objects.exists()
    assert _opens() == []


def test_an_application_without_a_direct_approval_counts_zero() -> None:
    application = direct_application()
    _flags(application, 3)
    _write(application, direct_approved_at=None, direct_approved_by=None)
    application.refresh_from_db()

    assert review_flag_count(application, now=timezone.now()) == 0


def test_the_next_run_after_an_unsuspension_counts_again() -> None:
    application = direct_application()
    _flags(application, 3)
    _write(application, suspended_at=timezone.now())
    assert open_flag_reviews() == 0

    _write(application, suspended_at=None)

    assert open_flag_reviews() == 1


# What changed after the list was read


def _change_before_open(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, Any] | None
) -> None:
    """Change the application (or lose it, with None) between the first count and the
    locked one."""
    real = reviews._open_one

    def changed(candidate: PartnerApplication, threshold: int, now: datetime) -> bool:
        if change is None:
            # An application with matches cannot be deleted: name one that is
            # not there.
            candidate = PartnerApplication(
                pk=candidate.pk + 1000, direct_approved_at=candidate.direct_approved_at
            )
        else:
            _write(candidate, **change)
        return real(candidate, threshold, now)

    monkeypatch.setattr(reviews, "_open_one", changed)


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"direct_approved_at": NOW}, id="approved again"),
        pytest.param({"suspended_at": NOW}, id="suspended"),
        pytest.param(None, id="gone"),
    ],
)
def test_the_locked_check_sees_what_changed(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, Any] | None
) -> None:
    _flags(direct_application(), 3)
    _change_before_open(monkeypatch, change)

    assert open_flag_reviews() == 0
    assert not ApplicationReview.objects.exists()


def test_a_database_error_on_one_application_is_counted_and_raised(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    first = direct_application(name=NAME)
    second = direct_application()
    _flags(first, 3)
    _flags(second, 3)
    real = reviews._open_one

    def broken(candidate: PartnerApplication, threshold: int, now: datetime) -> bool:
        if candidate.pk == first.pk:
            raise DatabaseError("made-up")
        return real(candidate, threshold, now)

    monkeypatch.setattr(reviews, "_open_one", broken)

    with pytest.raises(ReviewOpenFailed) as raised:
        open_flag_reviews()

    assert raised.value.failed == 1
    assert str(raised.value) == "1 application reviews could not be opened."
    assert ApplicationReview.objects.get().application_id == second.pk
    assert f"application {first.pk}" in caplog.text
    assert NAME not in caplog.text
