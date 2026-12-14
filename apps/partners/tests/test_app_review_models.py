"""The app review model (#560, ADR 0128). Made-up data only."""

from typing import Any

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.utils import timezone

from apps.audit.models import AuditAction
from apps.matches.permissions import MODERATOR_GROUP, MODERATOR_PERMISSIONS
from apps.partners.models import ApplicationReview, ReviewCloseRule
from apps.partners.tests.factories import approved_application

pytestmark = pytest.mark.django_db


def test_two_open_reviews_on_one_application_are_refused_by_the_database() -> None:
    application = approved_application()
    ApplicationReview.objects.create(application=application, flag_count=3)

    with pytest.raises(IntegrityError), transaction.atomic():
        ApplicationReview.objects.create(application=application, flag_count=4)


def test_the_message_for_a_second_open_review_is_fixed_text() -> None:
    application = approved_application(name="Made-up Person Name")
    ApplicationReview.objects.create(application=application, flag_count=3)

    with pytest.raises(ValidationError) as raised:
        ApplicationReview(application=application, flag_count=4).full_clean()

    assert raised.value.messages == ["This application already has an open review."]


def test_a_closed_review_allows_a_new_open_one() -> None:
    application = approved_application()
    closed = ApplicationReview.objects.create(
        application=application,
        flag_count=3,
        closed_at=timezone.now(),
        close_rule=ReviewCloseRule.MODERATOR,
    )

    opened = ApplicationReview.objects.create(application=application, flag_count=3)

    assert opened.is_open
    assert not closed.is_open
    assert application.app_reviews.count() == 2


def test_another_application_may_have_its_own_open_review() -> None:
    for _ in range(2):
        ApplicationReview.objects.create(
            application=approved_application(), flag_count=3
        )

    assert ApplicationReview.objects.filter(closed_at__isnull=True).count() == 2


@pytest.mark.parametrize("rule", ReviewCloseRule.values)
def test_every_close_rule_is_allowed_on_a_closed_review(rule: str) -> None:
    ApplicationReview.objects.create(
        application=approved_application(),
        flag_count=3,
        closed_at=timezone.now(),
        close_rule=rule,
    )

    assert ApplicationReview.objects.get().close_rule == rule


@pytest.mark.parametrize(
    ("closed", "rule"),
    [(False, "moderator"), (True, ""), (True, "made_up")],
)
def test_a_close_and_its_rule_go_together(closed: bool, rule: str) -> None:
    values: dict[str, Any] = {"close_rule": rule}
    if closed:
        values["closed_at"] = timezone.now()

    with pytest.raises(IntegrityError), transaction.atomic():
        ApplicationReview.objects.create(
            application=approved_application(), flag_count=3, **values
        )


def test_an_application_with_a_review_cannot_be_deleted() -> None:
    application = approved_application()
    ApplicationReview.objects.create(application=application, flag_count=3)

    with pytest.raises(ProtectedError):
        application.delete()


def test_str_names_the_row_only() -> None:
    application = approved_application(name="Made-up Person Name")
    review = ApplicationReview.objects.create(application=application, flag_count=3)

    assert str(review) == f"Application review {review.pk}"


def test_a_wrong_application_id_is_refused_without_repeating_it() -> None:
    review = ApplicationReview(flag_count=3)
    review.application_id = "MARKER"  # type: ignore[assignment]

    with pytest.raises(ValidationError) as raised:
        review.clean_fields()

    assert raised.value.message_dict["application"] == [
        "Choose an existing partner application."
    ]


def test_the_moderator_group_may_view_reviews_and_nothing_more() -> None:
    group = Group.objects.get(name=MODERATOR_GROUP)
    codes = {
        p.codename
        for p in group.permissions.filter(
            content_type__app_label="partners",
            content_type__model="applicationreview",
        )
    }

    assert codes == {"view_applicationreview"}
    assert "partners.view_applicationreview" in MODERATOR_PERMISSIONS
    assert ApplicationReview._meta.default_permissions == ("view",)


def test_the_review_audit_actions_exist() -> None:
    assert AuditAction("application_review.open").name == "APPLICATION_REVIEW_OPEN"
    assert AuditAction("application_review.close").name == "APPLICATION_REVIEW_CLOSE"
