"""The data migration suspends each approved application whose owner is not
an admin of the Organizer that owns it (ADR 0185).

As a suspension by the service does: its pending first direct approval is
cleared, its tokens end, its Link Consents go, and one Audit Event with no
actor says why. Every other application stays as it is, and no email is
sent. The test runs inside the test transaction, which rolls back, so the
schema ends at the latest migration again. Made-up data only.
"""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone
from oauth2_provider.models import (
    get_access_token_model,
    get_grant_model,
    get_refresh_token_model,
)

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import MemberRole, OrganizerMember
from apps.clubs.tests.factories import verified_organizer
from apps.emails.models import QueuedEmail
from apps.partners.approval import FORMER_ADMIN_REASON, suspend_application
from apps.partners.models import LinkConsent, PartnerApplication
from apps.partners.tests.factories import (
    approve,
    approved_application,
    reviewable_application,
    reviewer,
)

pytestmark = pytest.mark.django_db

BEFORE = [("partners", "0021_moderators_told_at")]
AFTER = [("partners", "0022_suspend_applications_of_former_admins")]


@pytest.fixture
def executor() -> Iterator[MigrationExecutor]:
    """A migration executor that leaves the schema at the latest migration."""
    migrator = MigrationExecutor(connection)
    yield migrator
    migrator.loader.build_graph()
    migrator.migrate(migrator.loader.graph.leaf_nodes())


def _migrate(executor: MigrationExecutor) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    executor.migrate(BEFORE)
    executor.loader.build_graph()
    executor.migrate(AFTER)


def _owned() -> PartnerApplication:
    return approve(
        reviewable_application(
            organizer=verified_organizer(), user=UserFactory.create(mfa=True)
        )
    )


def _membership(application: PartnerApplication) -> Any:
    return OrganizerMember.objects.filter(account=application.user)


def _tokens(application: PartnerApplication) -> None:
    later = timezone.now() + timedelta(hours=1)
    player = UserFactory.create()
    access = get_access_token_model().objects.create(
        application=application, token="made-up-access", expires=later, scope="x"
    )
    get_refresh_token_model().objects.create(
        application=application,
        user=player,
        token="made-up-refresh",
        access_token=access,
    )
    get_grant_model().objects.create(
        application=application,
        user=player,
        code="made-up-code",
        expires=later,
        redirect_uri="https://partner.example.com/callback",
    )
    LinkConsent.objects.create(
        account=player,
        application=application,
        scope="profile:read",
        first_granted_at=timezone.now(),
        granted_at=timezone.now(),
    )


def _without_owner_admin() -> tuple[PartnerApplication, PartnerApplication]:
    gone, demoted = _owned(), _owned()
    _membership(gone).delete()
    _membership(demoted).update(role=MemberRole.MATCH_MANAGER)
    return gone, demoted


def _suspend_events() -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(action=AuditAction.OAUTH_APP_SUSPEND).order_by("id")
    )


def test_an_application_of_a_former_admin_is_suspended(
    executor: MigrationExecutor,
) -> None:
    gone, demoted = _without_owner_admin()
    _tokens(gone)
    PartnerApplication.objects.filter(pk=gone.pk).update(
        direct_first_approved_at=timezone.now(),
        direct_first_approved_by=UserFactory.create(),
    )
    before = QueuedEmail.objects.count()

    _migrate(executor)

    stored = PartnerApplication.objects.get(pk=gone.pk)
    assert stored.suspended_at is not None
    assert stored.approved_at == gone.approved_at
    assert stored.direct_first_approved_at is None
    assert stored.direct_first_approved_by_id is None
    assert PartnerApplication.objects.get(pk=demoted.pk).suspended_at is not None
    assert not get_access_token_model().objects.exists()
    assert not get_grant_model().objects.exists()
    assert get_refresh_token_model().objects.get().revoked is not None
    assert not LinkConsent.objects.exists()
    first, second = _suspend_events()
    assert (first.target_object_id, second.target_object_id) == (
        str(gone.pk),
        str(demoted.pk),
    )
    assert first.target_content_type == ContentType.objects.get_for_model(
        PartnerApplication
    )
    assert first.actor_user_id is None
    assert first.reason == FORMER_ADMIN_REASON
    assert first.after is not None
    # The refresh token, the access token, and the code.
    assert first.after["credentials_ended"] == 3
    assert second.after is not None
    assert second.after["credentials_ended"] == 0
    assert QueuedEmail.objects.count() == before


def test_its_event_has_the_same_keys_as_the_service_records(
    executor: MigrationExecutor,
) -> None:
    by_service = _owned()
    suspend_application(by_service, actor=reviewer(), reason="Made-up reason.")
    gone = _owned()
    _membership(gone).delete()

    _migrate(executor)

    service, migration = _suspend_events()
    assert service.before is not None
    assert service.after is not None
    assert migration.before is not None
    assert migration.after is not None
    assert set(migration.before) == set(service.before)
    assert set(migration.after) == set(service.after)
    assert migration.before["approved_by"] == gone.approved_by_id
    assert migration.before["suspended_at"] is None
    assert migration.after["suspended_at"] is not None


def test_every_other_application_stays_as_it_is(executor: MigrationExecutor) -> None:
    _owned()
    approved_application(user=UserFactory.create())
    suspended = _owned()
    suspend_application(suspended, actor=reviewer(), reason="Made-up reason.")
    unapproved = reviewable_application(
        organizer=verified_organizer(), user=UserFactory.create(mfa=True)
    )
    for application in (suspended, unapproved):
        _membership(application).delete()
    rows = PartnerApplication.objects.order_by("pk")
    before = list(rows.values())

    _migrate(executor)

    assert list(rows.all().values()) == before
    assert len(_suspend_events()) == 1


def test_refresh_tokens_that_share_a_checksum_each_end(
    executor: MigrationExecutor,
) -> None:
    gone = _owned()
    _membership(gone).delete()
    for _ in range(2):
        get_refresh_token_model().objects.create(
            application=gone, user=UserFactory.create(), token="made-up-same"
        )

    _migrate(executor)

    assert not get_refresh_token_model().objects.filter(revoked__isnull=True).exists()
