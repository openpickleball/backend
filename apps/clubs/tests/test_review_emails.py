"""The email to moderators when a review opens (#977, ADR 0184).

``tell_moderators`` queues one email to each moderator who may act on an
open Re-review or app review, and once more when flags follow an added
admin (``test_rereview_later_flags.py``). Who may act is the services' own
rule. Moderators are told at most ``REVIEWS_TOLD_A_DAY`` times on a UTC
day, and the rest waits for a later one. Made-up data only.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import NoReturn

import pytest
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings as django_settings
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.core.mail import EmailMultiAlternatives
from django.utils import timezone
from pytest_django.fixtures import Settings
from redis.exceptions import ConnectionError as RedisConnectionError

from apps.accounts.deleted import DELETED_EMAIL_DOMAIN, DELETED_EMAIL_PREFIX
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.clubs import review_emails as module
from apps.clubs.models import MemberRole, OrganizerRereview, RereviewTrigger
from apps.clubs.review_emails import (
    ADDED_ADMINS_TOLD_A_DAY,
    REVIEWS_TOLD_A_DAY,
    ReviewEmailsFailed,
    render_review_email,
    tell_moderators,
)
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verified_organizer,
    verify_login_address,
)
from apps.clubs.tests.review_email_builders import (
    moderator,
    open_app_review_row,
    open_rereview_row,
    review_emails,
    told,
)
from apps.emails import budget
from apps.emails.models import QueuedEmail
from apps.emails.tests.hygiene import assert_clean_message
from apps.partners.models import ApplicationReview, PartnerApplication

pytestmark = pytest.mark.django_db

LOGGER = "apps.clubs.review_emails"
NOON = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
TO = "made-up-moderator@example.org"
ADMIN, FLAGS = RereviewTrigger.ADMIN_ADDED, RereviewTrigger.UNUSUAL_FLAGS


def _html(message: EmailMultiAlternatives) -> str:
    [(content, _kind)] = message.alternatives
    return str(content)


# One email for each moderator and review


def test_each_moderator_gets_one_email_once() -> None:
    first, second = moderator(), moderator()
    review = open_rereview_row()

    assert tell_moderators(NOON) == 1
    assert tell_moderators(NOON + timedelta(minutes=15)) == 0
    assert tell_moderators(NOON + timedelta(days=3)) == 0

    assert told() == sorted([first.email, second.email])
    review.refresh_from_db()
    assert review.moderators_told_at == NOON
    assert review.is_open


def test_an_app_review_is_told_too() -> None:
    account = moderator()
    review = open_app_review_row()

    assert tell_moderators(NOON) == 1
    assert tell_moderators(NOON) == 0

    assert told() == [account.email]
    review.refresh_from_db()
    assert review.moderators_told_at == NOON


def test_a_review_closed_before_the_check_gets_none() -> None:
    moderator()
    now = timezone.now()
    rereview = open_rereview_row()
    OrganizerRereview.objects.filter(pk=rereview.pk).update(
        closed_at=now, close_rule="moderator"
    )
    review = open_app_review_row()
    ApplicationReview.objects.filter(pk=review.pk).update(
        closed_at=now, close_rule="moderator"
    )

    assert tell_moderators() == 0

    assert told() == []


@pytest.mark.parametrize("change", ["closed_at", "moderators_told_at"])
def test_a_review_that_changes_after_the_list_was_read_gets_none(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """Another run, or a moderator, can be first: the locked row counts."""
    moderator()
    review = open_rereview_row()
    untold = module._untold

    def read_then_changed() -> object:
        found = untold()
        OrganizerRereview.objects.filter(pk=review.pk).update(**{change: NOON})
        return found

    monkeypatch.setattr(module, "_untold", read_then_changed)

    assert tell_moderators(NOON) == 0

    assert told() == []


def test_it_records_no_audit_event() -> None:
    moderator()
    open_rereview_row()
    before = AuditEvent.objects.count()

    tell_moderators(NOON)

    assert AuditEvent.objects.count() == before


# Who gets it


def _inactive() -> User:
    account = moderator()
    User.objects.filter(pk=account.pk).update(is_active=False)
    return account


def _not_staff() -> User:
    account = moderator()
    User.objects.filter(pk=account.pk).update(is_staff=False)
    return account


def _no_permission() -> User:
    account: User = UserFactory.create(is_staff=True)
    verify_login_address(account)
    return account


def _no_view_permission() -> User:
    """May act by the services' rules, but cannot open either list."""
    account = _no_permission()
    for app_label, codename in (
        ("clubs", "verify_organizer"),
        ("partners", "review_partnerapplication"),
    ):
        account.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )
    return account


def _view_permission_only() -> User:
    account = _no_permission()
    for app_label, codename in (
        ("clubs", "view_organizerrereview"),
        ("partners", "view_applicationreview"),
    ):
        account.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )
    return account


def _no_method() -> User:
    return moderator(mfa=False)


def _unverified_address() -> User:
    return moderator(verified=False)


def _another_address_verified() -> User:
    account = moderator(verified=False)
    EmailAddress.objects.create(
        user=account, email="made-up-other@example.org", verified=True
    )
    return account


def _placeholder_address() -> User:
    account = moderator()
    address = f"{DELETED_EMAIL_PREFIX}1@{DELETED_EMAIL_DOMAIN}"
    User.objects.filter(pk=account.pk).update(email=address)
    EmailAddress.objects.filter(user=account).update(email=address)
    return account


@pytest.mark.parametrize(
    "excluded",
    [
        _inactive,
        _not_staff,
        _no_permission,
        _no_view_permission,
        _view_permission_only,
        _no_method,
        _unverified_address,
        _another_address_verified,
        _placeholder_address,
    ],
)
def test_who_gets_none(excluded: object) -> None:
    assert callable(excluded)
    excluded()
    account = moderator()
    open_rereview_row()
    open_app_review_row()

    assert tell_moderators(NOON) == 2

    assert told() == [account.email, account.email]


def test_a_superuser_gets_one_of_each() -> None:
    account: User = UserFactory.create(is_staff=True, is_superuser=True)
    verify_login_address(account)
    open_rereview_row()
    open_app_review_row()

    tell_moderators(NOON)

    assert told() == [account.email, account.email]


def test_a_code_method_does_not_count_while_only_a_passkey_opens_the_admin(
    settings: Settings,
) -> None:
    settings.ADMIN_WEBAUTHN_ORIGIN = "https://admin.made-up.example.org"
    settings.ADMIN_REQUIRE_PASSKEY = True
    moderator()
    with_passkey = moderator()
    Authenticator.objects.create(
        user=with_passkey, type=Authenticator.Type.WEBAUTHN, data={"name": "Made up"}
    )
    open_rereview_row()
    open_app_review_row()

    tell_moderators(NOON)

    assert told() == [with_passkey.email, with_passkey.email]


@pytest.mark.parametrize("role", MemberRole.values)
def test_a_member_of_the_organizer_gets_none(role: str) -> None:
    organizer = verified_organizer()
    member, other = moderator(), moderator()
    OrganizerMemberFactory.create(organizer=organizer, account=member, role=role)
    open_rereview_row(organizer)

    assert tell_moderators(NOON) == 1

    assert told() == [other.email]


def test_a_member_still_gets_the_email_about_another_organizer() -> None:
    member = moderator()
    OrganizerMemberFactory.create(
        organizer=verified_organizer(), account=member, role=MemberRole.ADMIN
    )
    open_rereview_row()

    tell_moderators(NOON)

    assert told() == [member.email]


def test_the_owner_of_the_application_gets_none() -> None:
    owner, other = moderator(), moderator()
    review = open_app_review_row()
    PartnerApplication.objects.filter(pk=review.application_id).update(user=owner)

    assert tell_moderators(NOON) == 1

    assert told() == [other.email]


@pytest.mark.parametrize("role", MemberRole.values)
def test_a_member_of_the_owning_organizer_gets_none(role: str) -> None:
    organizer = OrganizerFactory.create()
    member, other = moderator(), moderator()
    OrganizerMemberFactory.create(organizer=organizer, account=member, role=role)
    review = open_app_review_row()
    PartnerApplication.objects.filter(pk=review.application_id).update(
        organizer=organizer
    )

    assert tell_moderators(NOON) == 1

    assert told() == [other.email]


# What it says


def test_the_email_about_flags_on_an_organizers_matches() -> None:
    message = render_review_email(
        TO, organizer_code="O-MADE", trigger=FLAGS, flag_count=3, opened_at=NOON
    )

    assert_clean_message(message)
    assert message.subject == "Review needed: organizer O-MADE"
    assert message.to == [TO]
    for text in (str(message.body), _html(message)):
        assert "organizer O-MADE" in text
        assert "its matches got 3 unusual submission flags" in text
        assert "30 December 2026 at 12:00 UTC" in text
        assert "Organizer rereviews" in text
        assert "has not told the organizer" in text
        assert "may review organizers" in text
        assert "partner application" not in text
        assert "an admin was added" not in text


def test_the_email_about_an_added_admin() -> None:
    message = render_review_email(
        TO, organizer_code="O-MADE", trigger=ADMIN, flag_count=None, opened_at=NOON
    )

    assert_clean_message(message)
    assert message.subject == "Review needed: organizer O-MADE"
    for text in (str(message.body), _html(message)):
        assert "an admin was added to it" in text
        assert "flag" not in text


def test_the_email_about_an_application() -> None:
    message = render_review_email(
        TO, organizer_code=None, trigger=None, flag_count=4, opened_at=NOON
    )

    assert_clean_message(message)
    assert message.subject == "Review needed: a partner application"
    for text in (str(message.body), _html(message)):
        assert "a partner application" in text
        assert "4 unusual submission flags" in text
        assert "30 December 2026 at 12:00 UTC" in text
        assert "Application reviews" in text
        assert "not told the application's owner" in text.replace("&#x27;", "'")
        assert "may review partner applications" in text
        assert "organizer" not in text.lower()


@pytest.mark.parametrize("code", ["O-MADE", None])
def test_one_flag_is_singular(code: str | None) -> None:
    message = render_review_email(
        TO,
        organizer_code=code,
        trigger=FLAGS if code else None,
        flag_count=1,
        opened_at=NOON,
    )

    for text in (str(message.body), _html(message)):
        assert "got 1 unusual submission flag." in text


def test_it_names_the_lists_as_the_admin_does() -> None:
    """A moderator looks for these words on the admin's first page."""
    for model, code in ((OrganizerRereview, "O-MADE"), (ApplicationReview, None)):
        message = render_review_email(
            TO,
            organizer_code=code,
            trigger=FLAGS if code else None,
            flag_count=3,
            opened_at=NOON,
        )
        title = str(model._meta.verbose_name_plural)
        title = title[:1].upper() + title[1:]
        assert f'"{title}"' in str(message.body)


def test_the_queued_emails_hold_no_name_id_or_link() -> None:
    account = moderator()
    organizer = verified_organizer(name="Made-up Smash Society")
    open_rereview_row(organizer)
    review = open_app_review_row(name="Made-up Dink Robot")
    client_id = review.application.client_id

    tell_moderators(NOON)

    rows = review_emails()
    assert len(rows) == 2
    for row in rows:
        everything = f"{row.subject}\n{row.body}\n{row.html}"
        for hidden in (
            "Smash Society",
            "Dink Robot",
            client_id,
            account.email,
            django_settings.ADMIN_URL,
            "href",
            "http://",
        ):
            assert hidden not in everything, hidden
        assert "https://" not in row.body
    assert organizer.public_code in rows[0].subject + rows[1].subject


# The day's bound and the email budget


def test_it_is_sent_and_counted_past_the_daily_budget(
    settings: Settings, django_capture_on_commit_callbacks: object
) -> None:
    settings.EMAIL_DAILY_BUDGET = 10
    settings.EMAIL_DIGEST_RESERVE = 2
    key = budget.counter_key(timezone.now().astimezone(UTC).date())
    cache.set(key, 50, 600)
    moderator()
    open_rereview_row()

    assert callable(django_capture_on_commit_callbacks)
    with django_capture_on_commit_callbacks(execute=True):
        assert tell_moderators() == 1

    assert cache.get(key) == 51


def test_reviews_past_the_bound_wait_for_the_next_utc_day(
    caplog: pytest.LogCaptureFixture,
) -> None:
    moderator()
    reviews = [
        open_rereview_row(opened_at=NOON - timedelta(minutes=60 - n))
        for n in range(REVIEWS_TOLD_A_DAY + 2)
    ]
    late = datetime(2026, 12, 30, 23, 59, tzinfo=UTC)

    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert tell_moderators(NOON) == REVIEWS_TOLD_A_DAY
        assert tell_moderators(NOON + timedelta(minutes=15)) == 0
        assert tell_moderators(late) == 0

    [record] = caplog.records
    assert record.levelno == logging.ERROR
    assert "waiting for a later day: 2 " in record.getMessage()
    waiting = OrganizerRereview.objects.filter(moderators_told_at=None)
    assert list(waiting.order_by("pk")) == reviews[-2:]

    assert tell_moderators(datetime(2026, 12, 31, 0, 2, tzinfo=UTC)) == 2
    assert len(review_emails()) == REVIEWS_TOLD_A_DAY + 2


def test_the_bound_counts_both_kinds_and_closed_reviews() -> None:
    moderator()
    for _ in range(REVIEWS_TOLD_A_DAY - 1):
        open_rereview_row()
    assert tell_moderators(NOON) == REVIEWS_TOLD_A_DAY - 1
    OrganizerRereview.objects.update(closed_at=NOON, close_rule="moderator")
    open_app_review_row()
    open_app_review_row()

    assert tell_moderators(NOON) == 1


def test_reviews_opened_by_flags_go_first_and_the_oldest_of_them() -> None:
    moderator()
    added = open_rereview_row(flag_count=None, opened_at=NOON - timedelta(days=9))
    newer = open_rereview_row(opened_at=NOON - timedelta(hours=1))
    app = open_app_review_row(opened_at=NOON - timedelta(hours=2), flag_count=7)
    oldest = open_rereview_row(opened_at=NOON - timedelta(hours=3))

    assert tell_moderators(NOON) == 4

    assert [row.subject for row in review_emails()] == [
        f"Review needed: organizer {oldest.organizer.public_code}",
        "Review needed: a partner application",
        f"Review needed: organizer {newer.organizer.public_code}",
        f"Review needed: organizer {added.organizer.public_code}",
    ]
    assert app.is_open


def test_reviews_with_no_flags_take_half_of_the_day_at_most(
    caplog: pytest.LogCaptureFixture,
) -> None:
    moderator()
    for _ in range(ADDED_ADMINS_TOLD_A_DAY + 1):
        open_rereview_row(flag_count=None)

    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert tell_moderators(NOON) == ADDED_ADMINS_TOLD_A_DAY
        assert tell_moderators(NOON + timedelta(minutes=15)) == 0

    [message] = caplog.messages
    assert "waiting for a later day: 1 " in message

    assert tell_moderators(NOON + timedelta(days=1)) == 1


def test_a_second_telling_about_one_review_counts_too() -> None:
    """Five added admins, then flags on all of them: the day is used up, and
    the flags never free a place for a sixth added admin."""
    moderator()
    for _ in range(ADDED_ADMINS_TOLD_A_DAY):
        open_rereview_row(flag_count=None)
    assert tell_moderators(NOON) == ADDED_ADMINS_TOLD_A_DAY
    OrganizerRereview.objects.update(flag_count=3)
    open_rereview_row(flag_count=None)
    later = NOON + timedelta(minutes=15)

    assert tell_moderators(later) == ADDED_ADMINS_TOLD_A_DAY
    open_rereview_row(flag_count=3)
    assert tell_moderators(later + timedelta(minutes=15)) == 0

    assert tell_moderators(NOON + timedelta(days=1)) == 2


def test_one_telling_of_both_causes_counts_once() -> None:
    moderator()
    for _ in range(ADDED_ADMINS_TOLD_A_DAY):
        open_rereview_row(flag_count=None)
    OrganizerRereview.objects.update(flag_count=3)
    assert tell_moderators(NOON) == ADDED_ADMINS_TOLD_A_DAY
    for _ in range(ADDED_ADMINS_TOLD_A_DAY):
        open_rereview_row(flag_count=None)

    # They have flags, so five with none still have their places.
    assert tell_moderators(NOON + timedelta(minutes=15)) == ADDED_ADMINS_TOLD_A_DAY


# Nobody to tell


def test_a_review_nobody_can_be_told_of_waits_and_is_logged_once_a_day(
    caplog: pytest.LogCaptureFixture,
) -> None:
    organizer = verified_organizer()
    member = moderator()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    nobody = open_rereview_row(organizer, opened_at=NOON - timedelta(days=1))
    for _ in range(REVIEWS_TOLD_A_DAY - 1):
        open_rereview_row()

    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert tell_moderators(NOON) == REVIEWS_TOLD_A_DAY - 1
        # It used none of the day's bound: one more review is told.
        open_rereview_row()
        assert tell_moderators(NOON + timedelta(minutes=15)) == 1
        [record] = caplog.records
        assert tell_moderators(NOON + timedelta(days=1)) == 0

    assert record.levelno == logging.ERROR
    assert "no moderator who can be emailed: 1." in record.getMessage()
    assert len(caplog.records) == 2
    nobody.refresh_from_db()
    assert nobody.moderators_told_at is None

    another = moderator()
    assert tell_moderators(NOON + timedelta(days=1, minutes=15)) == 1
    assert told().count(another.email) == 1


def test_a_cache_error_never_hides_the_log_line(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    open_rereview_row()

    def down(*args: object, **kwargs: object) -> NoReturn:
        raise RedisConnectionError("made-up")

    monkeypatch.setattr(cache, "add", down)

    with caplog.at_level(logging.ERROR, logger=LOGGER):
        assert tell_moderators(NOON) == 0

    assert any("no moderator" in message for message in caplog.messages)


# Failures


@pytest.mark.parametrize("broken", ["render_review_email", "queue_email"])
def test_one_failure_queues_nothing_for_that_review_and_the_others_go_out(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, broken: str
) -> None:
    first, second = moderator(), moderator()
    bad = open_rereview_row(opened_at=NOON - timedelta(hours=2))
    good = open_rereview_row(opened_at=NOON - timedelta(hours=1))
    real = getattr(module, broken)
    calls: list[int] = []

    def fails_on_the_second_call(*args: object, **kwargs: object) -> object:
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError(f"made-up {first.email}")
        return real(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(module, broken, fails_on_the_second_call)
        with (
            caplog.at_level(logging.INFO, logger=LOGGER),
            pytest.raises(ReviewEmailsFailed) as caught,
        ):
            tell_moderators(NOON)

    assert caught.value.failed == 1
    bad.refresh_from_db()
    good.refresh_from_db()
    assert bad.moderators_told_at is None
    assert good.moderators_told_at == NOON
    assert told() == sorted([first.email, second.email])
    [message] = caplog.messages
    assert str(bad.pk) in message
    assert "RuntimeError" in message
    for hidden in (first.email, second.email, bad.organizer.public_code, "made-up"):
        assert hidden not in message

    assert tell_moderators(NOON + timedelta(minutes=15)) == 1
    assert len(QueuedEmail.objects.filter(to=first.email)) == 2


def test_the_soft_time_limit_stops_the_run_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    moderator()
    open_rereview_row()
    open_rereview_row()
    calls: list[int] = []

    def out_of_time(*args: object, **kwargs: object) -> NoReturn:
        calls.append(1)
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(module, "queue_email", out_of_time)

    with pytest.raises(SoftTimeLimitExceeded):
        tell_moderators(NOON)

    assert len(calls) == 1
    assert not OrganizerRereview.objects.exclude(moderators_told_at=None).exists()
