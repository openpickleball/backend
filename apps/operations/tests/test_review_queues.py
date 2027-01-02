"""What is read of each review queue (#814, ADR 0165: OD3). Made-up data
only."""

from datetime import UTC, datetime, timedelta

import pytest
from django.apps import apps
from django.conf import settings
from django.contrib import admin
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import OrganizerVerificationQuestion
from apps.operations.review_queues import (
    QUEUES,
    ReviewQueue,
    closed_count_and_median,
    overdue_questions,
    waiting_and_oldest,
)
from apps.operations.tests.queue_records import QUEUE, make_item

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 27, 12, tzinfo=UTC)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)

each_queue = pytest.mark.parametrize("queue", QUEUES, ids=lambda queue: queue.slug)


@each_queue
def test_the_number_waiting_and_the_age_of_the_oldest(queue: ReviewQueue) -> None:
    assert waiting_and_oldest(queue, NOW) == (0, 0)
    make_item(queue.slug, NOW - 2 * DAY)
    make_item(queue.slug, NOW - HOUR)
    make_item(queue.slug, NOW - 9 * DAY, NOW - DAY)

    assert waiting_and_oldest(queue, NOW) == (2, 2 * 86400)


@each_queue
def test_what_was_closed_in_the_past_30_days(queue: ReviewQueue) -> None:
    make_item(queue.slug, NOW - DAY)
    make_item(queue.slug, NOW - 40 * DAY, NOW - 31 * DAY)
    for hours in (1, 2, 3):
        make_item(queue.slug, NOW - 10 * DAY, NOW - 10 * DAY + hours * HOUR)

    assert closed_count_and_median(queue, NOW) == (3, None)

    make_item(queue.slug, NOW - 10 * DAY, NOW - 10 * DAY + 4 * HOUR)
    assert closed_count_and_median(queue, NOW) == (4, None)

    make_item(queue.slug, NOW - 40 * DAY, NOW - 29 * DAY)
    assert closed_count_and_median(queue, NOW) == (5, 3 * 3600)


@each_queue
def test_od3_only_times_are_read(queue: ReviewQueue) -> None:
    make_item(queue.slug, NOW - DAY)
    model = apps.get_model(queue.model)

    with CaptureQueriesContext(
        connection,
    ) as queries:
        waiting_and_oldest(queue, NOW)
        closed_count_and_median(queue, NOW)

    assert len(queries) == 2
    others = {field.column for field in model._meta.concrete_fields} - {
        queue.opened,
        queue.closed,
        # The join of a question to its request.
        "request_id",
        "id",
    }
    for query in queries:
        assert not [name for name in others if f'"{name}"' in query["sql"]]


def test_a_question_waits_only_while_its_request_is_open() -> None:
    item = make_item("moderator_questions", NOW - 2 * DAY)
    assert isinstance(item, OrganizerVerificationQuestion)
    request = item.request
    request.closed_at = NOW - DAY
    request.save(update_fields=["closed_at"])

    assert waiting_and_oldest(QUEUE["moderator_questions"], NOW) == (0, 0)


def test_a_question_is_overdue_after_the_days_that_are_set() -> None:
    limit = timedelta(days=settings.ORGANIZER_VERIFICATION_REQUEST_DAYS)
    make_item("moderator_questions", NOW - limit + HOUR)
    make_item("moderator_questions", NOW - 2 * limit, NOW - DAY)
    assert overdue_questions(NOW) == 0

    late = make_item("moderator_questions", NOW - limit)
    assert overdue_questions(NOW) == 1

    assert isinstance(late, OrganizerVerificationQuestion)
    type(late.request).objects.filter(pk=late.request_id).update(closed_at=NOW)
    assert overdue_questions(NOW) == 0


@each_queue
def test_od26_the_permission_and_the_link_are_those_of_the_admin_list(
    queue: ReviewQueue, client: Client
) -> None:
    """The link shows the open items, and nobody without the permission."""
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))
    url = reverse(queue.changelist)
    listed = client.get(f"{url}?open=yes")
    assert listed.status_code == 200
    spec = listed.context["cl"].get_filters(listed.wsgi_request)[0]
    assert [one.value() for one in spec if getattr(one, "parameter_name", "") == "open"]

    options = listed.context["cl"].model._meta
    assert queue.seen_by == f"{options.app_label}.view_{options.model_name}"
    assert admin.site.is_registered(listed.context["cl"].model)


def test_each_queue_has_a_name_and_a_title_of_its_own() -> None:
    assert len({queue.slug for queue in QUEUES}) == len(QUEUES) == 8
    assert len({queue.title for queue in QUEUES}) == 8
