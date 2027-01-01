"""The 15 minute check that opens reviews and tells moderators (#977, ADR
0184).

``open_unusual_reviews`` opens Re-reviews and app reviews on unusual
submission flags, then emails the moderators of every open review they were
not told of, whatever opened it. The daily task keeps only the work on stale
requests. Made-up data only.
"""

from collections.abc import Callable
from typing import Any, NoReturn

import pytest
from allauth.account.models import EmailAddress
from celery.exceptions import SoftTimeLimitExceeded
from celery.schedules import crontab
from django.conf import settings as django_settings
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs import tasks
from apps.clubs.models import MemberRole, Organizer, OrganizerRereview
from apps.clubs.review_emails import ReviewEmailsFailed
from apps.clubs.self_service import accept_invite, invite_member
from apps.clubs.tests.factories import (
    OrganizerMemberFactory,
    verified_organizer,
    verify_login_address,
)
from apps.clubs.tests.review_email_builders import moderator, review_emails, told
from apps.emails.models import QueuedEmail
from apps.events.models import Event
from apps.matches.models import FlagReason, FlagRule, Match, MatchFlag
from apps.matches.results_files import process_results_file
from apps.matches.tests.factories import MatchFactory, direct_application
from apps.matches.tests.results_file_builders import organizer_member, row, upload
from apps.notifications.models import Notification
from apps.partners.models import ApplicationReview, PartnerApplication
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingHistory, RatingState
from apps.webhooks.models import WebhookEvent
from config.celery import app as celery_app

pytestmark = pytest.mark.django_db


def _send_results_file(event: Event, member: User, rows: int = 4) -> None:
    """Record ``rows`` matches of new players through a results file."""
    lines = [
        row(PlayerFactory.create(), PlayerFactory.create(), loser)
        for loser in range(rows)
    ]
    results_file = upload(member, event, lines)
    process_results_file(results_file.pk)


def _flagged_application() -> PartnerApplication:
    application = direct_application()
    for _ in range(3):
        MatchFlag.objects.create(
            match=MatchFactory.create(
                direct=True, submitted_by_application=application
            ),
            reason=FlagReason.UNUSUAL_SUBMISSION,
            rule=FlagRule.DAILY_VOLUME,
        )
    return application


def _unchanged() -> dict[str, list[dict[str, Any]]]:
    """Every row that a review must leave as it is."""
    return {
        str(model): [
            dict(row) for row in model._default_manager.order_by("pk").values()
        ]
        for model in (
            Match,
            MatchFlag,
            RatingState,
            RatingHistory,
            Organizer,
            PartnerApplication,
        )
    }


@pytest.fixture
def _small_batches(settings: Settings) -> None:
    settings.UNUSUAL_SUBMISSION_BATCH_SIZE = 2


# The schedule


def test_the_task_and_its_beat_entry() -> None:
    task = tasks.open_unusual_reviews
    assert task.name == "apps.clubs.tasks.open_unusual_reviews"
    assert celery_app.amqp.router.route({}, task.name)["queue"].name == "default"
    assert (task.soft_time_limit, task.time_limit) == (240, 300)
    entry = django_settings.CELERY_BEAT_SCHEDULE["open-unusual-reviews"]
    assert entry["task"] == task.name
    assert entry["schedule"] == crontab(minute="2-59/15")
    assert entry["options"] == {"expire_seconds": 900}


def test_the_daily_task_opens_and_sends_nothing() -> None:
    moderator()
    _flagged_application()

    assert tasks.review_organizer_verifications() == 0

    assert not ApplicationReview.objects.exists()
    assert told() == []


# From a results file to one email


@pytest.mark.usefixtures("_small_batches")
def test_a_flagged_results_file_gives_one_email_and_later_flags_none() -> None:
    first, second = moderator(), moderator()
    event, member = organizer_member()
    _send_results_file(event, member)
    assert Match.objects.count() == 4

    # Opened and told: one of each.
    assert tasks.open_unusual_reviews() == 2

    assert told() == sorted([first.email, second.email])
    assert {e.subject for e in review_emails()} == {
        f"Review needed: organizer {event.organizer.public_code}"
    }
    assert "its matches got 4 unusual submission flags" in review_emails()[0].body

    _send_results_file(event, member)
    assert MatchFlag.objects.filter(rule=FlagRule.LARGE_BATCH).count() == 8
    assert tasks.open_unusual_reviews() == 0

    assert len(review_emails()) == 2
    assert OrganizerRereview.objects.count() == 1


@pytest.mark.usefixtures("_small_batches")
def test_the_check_changes_no_match_rating_or_authority(
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    moderator()
    event, member = organizer_member()
    with django_capture_on_commit_callbacks(execute=True):
        _send_results_file(event, member)
    assert RatingState.objects.count() == 8
    _flagged_application()
    before = _unchanged()

    assert tasks.open_unusual_reviews() == 4

    assert _unchanged() == before


@pytest.mark.usefixtures("_small_batches")
def test_the_organizer_and_the_partner_are_not_told() -> None:
    account = moderator()
    event, member = organizer_member()
    admin: User = moderator()
    OrganizerMemberFactory.create(
        organizer=event.organizer, account=admin, role=MemberRole.ADMIN
    )
    _send_results_file(event, member)
    application = _flagged_application()
    owner = moderator()
    PartnerApplication.objects.filter(pk=application.pk).update(user=owner)
    emails = set(QueuedEmail.objects.values_list("pk", flat=True))
    notifications = Notification.objects.count()
    events = WebhookEvent.objects.count()

    tasks.open_unusual_reviews()

    new = QueuedEmail.objects.exclude(pk__in=emails)
    # Each of the two hears only of the review they have no tie to.
    assert sorted(new.values_list("to", flat=True)) == sorted(
        [account.email, account.email, admin.email, owner.email]
    )
    [to_admin] = new.filter(to=admin.email)
    assert to_admin.subject == "Review needed: a partner application"
    [to_owner] = new.filter(to=owner.email)
    assert to_owner.subject == (
        f"Review needed: organizer {event.organizer.public_code}"
    )
    assert Notification.objects.count() == notifications
    assert WebhookEvent.objects.count() == events


def test_an_added_admin_is_told_of_at_the_next_check() -> None:
    account = moderator()
    organizer = verified_organizer()
    admin = UserFactory.create()
    verify_login_address(admin)
    OrganizerMemberFactory.create(
        organizer=organizer, account=admin, role=MemberRole.ADMIN
    )
    invitee = UserFactory.create()
    EmailAddress.objects.create(
        user=invitee, email=invitee.email, verified=True, primary=True
    )
    PlayerFactory.create(account=invitee)
    invite_member(organizer.pk, actor=admin, email=invitee.email, role=MemberRole.ADMIN)
    body = QueuedEmail.objects.filter(to=invitee.email).latest("pk").body
    key = body.split("/organizer/invites/")[1].split()[0]

    accept_invite(key, actor=invitee)

    # The self-service call itself queues no email to moderators.
    assert OrganizerRereview.objects.count() == 1
    assert told() == []

    assert tasks.open_unusual_reviews() == 1

    assert told() == [account.email]
    assert "an admin was added to it" in review_emails()[0].body


# The steps

STEPS = ["open_flag_rereviews", "open_flag_reviews", "tell_moderators"]


def _recorded(ran: list[str], step: str) -> Callable[[], int]:
    def run() -> int:
        ran.append(step)
        return 1

    return run


@pytest.mark.parametrize("broken", STEPS)
def test_one_steps_failure_never_skips_another(
    monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    ran: list[str] = []

    def fails() -> NoReturn:
        ran.append(broken)
        raise ReviewEmailsFailed(1)

    for step in STEPS:
        monkeypatch.setattr(tasks, step, _recorded(ran, step))
    monkeypatch.setattr(tasks, broken, fails)

    with pytest.raises(ReviewEmailsFailed):
        tasks.open_unusual_reviews()

    assert ran == STEPS


@pytest.mark.parametrize("out_at", STEPS)
def test_the_soft_time_limit_stops_the_task_at_once(
    monkeypatch: pytest.MonkeyPatch, out_at: str
) -> None:
    ran: list[str] = []

    def out_of_time() -> NoReturn:
        raise SoftTimeLimitExceeded

    for step in STEPS:
        monkeypatch.setattr(tasks, step, _recorded(ran, step))
    monkeypatch.setattr(tasks, out_at, out_of_time)

    with pytest.raises(SoftTimeLimitExceeded):
        tasks.open_unusual_reviews()

    assert ran == STEPS[: STEPS.index(out_at)]
