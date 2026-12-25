"""Closing an app review (#560, ADR 0128).

A moderator clears one with a reason, by the rules of every application
review action: the permission, MFA, and no tie to the application. A
revocation and the end of the direct approval close it in the same
transaction; a suspension leaves it open. No open or close changes
anything else. Made-up data only.
"""

from datetime import date
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.auth.models import AnonymousUser
from django.db import models, transaction
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.admin_actions import REASON_MAX_LENGTH
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import MemberRole
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.emails.models import QueuedEmail
from apps.matches.models import (
    FlagReason,
    FlagRule,
    Match,
    MatchFlag,
    MatchFormat,
    MatchParticipant,
    MatchType,
)
from apps.matches.services import record_match
from apps.matches.tests.factories import MatchFactory, direct_application
from apps.partners.approval import (
    CONFLICT,
    NOT_ALLOWED,
    REASON_MESSAGE,
    NotAllowedToReview,
    clear_application_review,
    revoke_application,
    set_scope_set,
    suspend_application,
    unsuspend_application,
    withdraw_direct,
)
from apps.partners.models import ApplicationReview, PartnerApplication
from apps.partners.reviews import open_flag_reviews
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import reviewer
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingHistory, RatingState
from apps.ratings.services import update_ratings_for_match
from apps.webhooks.models import WebhookEvent, WebhookEventType
from apps.webhooks.tests.factories import WebhookEndpointFactory

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

NAME = "Made-up Person Name"
REASON = "Made-up moderator reason."


def _flags(application: PartnerApplication, count: int = 3) -> None:
    for _ in range(count):
        MatchFlag.objects.create(
            match=MatchFactory.create(
                direct=True, submitted_by_application=application
            ),
            reason=FlagReason.UNUSUAL_SUBMISSION,
            rule=FlagRule.DAILY_VOLUME,
        )


def _opened(**kwargs: Any) -> ApplicationReview:
    """An open review of a new application with direct authority, opened by
    the daily count."""
    kwargs.setdefault("name", NAME)
    application = direct_application(requested_scope_set=ScopeSet.SUBMITTER, **kwargs)
    _flags(application)
    assert open_flag_reviews() == 1
    return ApplicationReview.objects.get(application=application)


def _closes() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=AuditAction.APPLICATION_REVIEW_CLOSE))


def _assert_closed(review: ApplicationReview, rule: str, actor: "_User") -> None:
    """``review`` is closed by ``rule``, with one Audit Event by ``actor``."""
    review.refresh_from_db()
    assert review.closed_at is not None
    assert review.close_rule == rule
    [event] = _closes()
    assert event.actor_user_id == actor.pk
    assert event.target_object_id == str(review.pk)
    assert event.reason == REASON
    assert event.before == {"closed_at": None, "close_rule": ""}
    assert isinstance(event.after, dict)
    assert set(event.after) == {"closed_at", "close_rule"}
    assert event.after["close_rule"] == rule
    assert event.after["closed_at"] is not None


# Clearing


def test_a_moderator_clears_one_with_a_reason() -> None:
    review = _opened()
    moderator = reviewer()

    assert clear_application_review(review, actor=moderator, reason=f"  {REASON} ")

    # The caller's instance too.
    assert review.close_rule == "moderator"
    assert not review.is_open
    _assert_closed(review, "moderator", moderator)


def test_the_same_flags_do_not_open_it_again_and_new_ones_do() -> None:
    review = _opened()
    clear_application_review(review, actor=reviewer(), reason=REASON)

    assert open_flag_reviews() == 0
    _flags(review.application, 2)
    assert open_flag_reviews() == 0

    _flags(review.application, 1)
    assert open_flag_reviews() == 1
    assert review.application.app_reviews.count() == 2


def test_clearing_twice_records_once() -> None:
    review = _opened()
    stale = ApplicationReview.objects.get(pk=review.pk)
    first, second = reviewer(), reviewer()

    assert clear_application_review(review, actor=first, reason=REASON)
    assert not clear_application_review(stale, actor=second, reason="Another reason.")

    _assert_closed(review, "moderator", first)


@pytest.mark.parametrize("reason", ["", "   ", "x" * (REASON_MAX_LENGTH + 1)])
def test_clearing_needs_a_reason(reason: str) -> None:
    review = _opened()

    with pytest.raises(ValueError) as raised:  # noqa: PT011
        clear_application_review(review, actor=reviewer(), reason=reason)

    assert str(raised.value) == REASON_MESSAGE
    review.refresh_from_db()
    assert review.is_open
    assert _closes() == []


def _without_permission() -> "_User":
    account: _User = UserFactory.create(is_staff=True)
    return account


def _without_mfa() -> "_User":
    account = reviewer()
    account.authenticator_set.all().delete()  # type: ignore[attr-defined]
    return account


def _inactive() -> "_User":
    return reviewer(is_active=False)


@pytest.mark.parametrize("make", [_without_permission, _without_mfa, _inactive])
def test_an_account_that_may_not_review_clears_nothing(make: Any) -> None:
    review = _opened()

    with pytest.raises(NotAllowedToReview, match=NOT_ALLOWED):
        clear_application_review(review, actor=make(), reason=REASON)

    review.refresh_from_db()
    assert review.is_open
    assert _closes() == []


def test_an_anonymous_visitor_clears_nothing() -> None:
    review = _opened()

    with pytest.raises(NotAllowedToReview, match=NOT_ALLOWED):
        clear_application_review(review, actor=AnonymousUser(), reason=REASON)

    review.refresh_from_db()
    assert review.is_open


def test_the_applications_owner_may_not_clear_it() -> None:
    review = _opened()
    owner = reviewer()
    PartnerApplication.objects.filter(pk=review.application_id).update(user=owner)

    with pytest.raises(NotAllowedToReview, match=CONFLICT):
        clear_application_review(review, actor=owner, reason=REASON)

    review.refresh_from_db()
    assert review.is_open
    assert _closes() == []


@pytest.mark.parametrize("role", MemberRole.values)
def test_a_member_of_the_owning_organizer_may_not_clear_it(role: str) -> None:
    organizer = verified_organizer()
    review = _opened(organizer=organizer)
    member = reviewer()
    OrganizerMemberFactory.create(organizer=organizer, account=member, role=role)

    with pytest.raises(NotAllowedToReview, match=CONFLICT):
        clear_application_review(review, actor=member, reason=REASON)

    review.refresh_from_db()
    assert review.is_open


def test_one_may_be_cleared_while_the_application_is_suspended() -> None:
    review = _opened()
    moderator = reviewer()
    suspend_application(review.application, actor=moderator, reason=REASON)

    assert clear_application_review(review, actor=moderator, reason=REASON)

    _assert_closed(review, "moderator", moderator)


# Revocation, and the end of the direct approval


def test_a_revocation_closes_it() -> None:
    review = _opened()
    moderator = reviewer()

    assert revoke_application(review.application, actor=moderator, reason=REASON)

    _assert_closed(review, "application_revoked", moderator)


def test_a_withdrawal_closes_it() -> None:
    review = _opened()
    moderator = reviewer()

    assert withdraw_direct(review.application, actor=moderator, reason=REASON)

    _assert_closed(review, "direct_approval_ended", moderator)


def test_a_scope_set_without_matches_write_closes_it() -> None:
    review = _opened()
    moderator = reviewer()

    assert set_scope_set(
        review.application,
        actor=moderator,
        scope_set=ScopeSet.READ_ONLY,
        reason=REASON,
    )

    _assert_closed(review, "direct_approval_ended", moderator)


def test_narrowing_to_a_set_with_matches_write_leaves_it_open() -> None:
    review = _opened()

    assert set_scope_set(
        review.application,
        actor=reviewer(),
        scope_set=ScopeSet.RESULTS_ONLY,
        reason=REASON,
    )

    review.refresh_from_db()
    assert review.is_open
    assert _closes() == []


def test_filling_an_empty_scope_set_with_matches_write_leaves_it_open() -> None:
    # An application approved before #28 has an empty Scope Set.
    review = _opened()
    PartnerApplication.objects.filter(pk=review.application_id).update(
        scope_set=ScopeSet.NONE
    )

    assert set_scope_set(
        review.application,
        actor=reviewer(),
        scope_set=ScopeSet.SUBMITTER,
        reason=REASON,
    )

    review.refresh_from_db()
    assert review.is_open
    assert _closes() == []


@pytest.mark.parametrize("change", [revoke_application, withdraw_direct])
def test_a_close_rolls_back_with_its_change(change: Any) -> None:
    review = _opened()

    with transaction.atomic():
        assert change(review.application, actor=reviewer(), reason=REASON)
        assert not ApplicationReview.objects.get(pk=review.pk).is_open
        transaction.set_rollback(True)

    assert ApplicationReview.objects.get(pk=review.pk).is_open


@pytest.mark.parametrize("change", [revoke_application, withdraw_direct])
def test_with_none_open_no_close_is_recorded(change: Any) -> None:
    review = _opened()
    clear_application_review(review, actor=reviewer(), reason=REASON)
    closed_at = review.closed_at

    assert change(review.application, actor=reviewer(), reason=REASON)

    assert len(_closes()) == 1
    review.refresh_from_db()
    assert review.closed_at == closed_at
    assert review.close_rule == "moderator"


def test_only_the_revoked_applications_review_is_closed() -> None:
    review = _opened()
    other = _opened()

    revoke_application(review.application, actor=reviewer(), reason=REASON)

    other.refresh_from_db()
    assert other.is_open


def test_a_suspension_and_its_end_leave_it_open() -> None:
    # An unsuspension checks the approval rules again.
    review = _opened(
        user=UserFactory.create(mfa=True),
        redirect_uris="https://partner.example.com/callback",
        security_contact_email="security@example.org",
        sharing_rules_accepted_at=timezone.now(),
    )
    moderator = reviewer()

    assert suspend_application(review.application, actor=moderator, reason=REASON)
    review.refresh_from_db()
    assert review.is_open
    assert open_flag_reviews() == 0

    assert unsuspend_application(review.application, actor=moderator, reason=REASON)
    assert open_flag_reviews() == 0
    review.refresh_from_db()
    assert review.is_open
    assert _closes() == []


# Nothing else changes


def _rows(model: type[models.Model]) -> list[dict[str, Any]]:
    return list(model._default_manager.order_by("pk").values())


def test_an_open_and_a_clear_change_nothing_else(
    django_capture_on_commit_callbacks: Any,
) -> None:
    application = direct_application(trial=False, name=NAME, user=UserFactory.create())
    WebhookEndpointFactory.create(
        application=application, events=list(WebhookEventType.values)
    )
    match = record_match(
        format=MatchFormat.SINGLES,
        team_a=[PlayerFactory.create()],
        team_b=[PlayerFactory.create()],
        games=((11, 7),),
        played_on=date(2026, 2, 1),
        submitted_by_application=application,
        match_type=MatchType.LEAGUE,
    ).match
    update_ratings_for_match(match.pk)
    _flags(application)
    watched = (
        Match,
        MatchParticipant,
        MatchFlag,
        RatingState,
        RatingHistory,
        PartnerApplication,
        QueuedEmail,
        WebhookEvent,
    )
    before = {model: _rows(model) for model in watched}
    assert before[RatingState]

    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        assert open_flag_reviews() == 1
        review = ApplicationReview.objects.get()
        assert {model: _rows(model) for model in watched} == before
        assert clear_application_review(review, actor=reviewer(), reason=REASON)

    assert callbacks == []
    assert {model: _rows(model) for model in watched} == before


def test_no_review_event_holds_the_applications_name() -> None:
    review = _opened()
    clear_application_review(review, actor=reviewer(), reason=REASON)

    events = AuditEvent.objects.filter(action__startswith="application_review.")
    assert events.count() == 2
    for event in events:
        assert NAME not in f"{event.before} {event.after} {event.reason}"
