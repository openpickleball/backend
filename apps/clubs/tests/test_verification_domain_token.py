"""Every open Verification Request has a random domain token (#373).

The Organizer publishes it as a DNS TXT record or a file on its website
to prove it controls the domain. ``request_verification`` gives a new
request one, and a data migration gives one to each open request made
before. A closed request keeps its blank token. The migration test runs
inside the test transaction, which rolls back, so the schema it migrates
back and forward ends at the latest migration again. Made-up data only.
"""

from collections.abc import Iterator

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import MemberRole, OrganizerVerificationRequest
from apps.clubs.self_service import request_verification
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    request_form,
    verify_login_address,
)

pytestmark = pytest.mark.django_db

BEFORE_FILL = [("clubs", "0012_close_statement_only_requests")]
AFTER_FILL = [("clubs", "0013_fill_domain_tokens")]
URLSAFE = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


def _request() -> OrganizerVerificationRequest:
    organizer = OrganizerFactory.create()
    admin = verify_login_address(UserFactory.create())
    OrganizerMemberFactory.create(
        organizer=organizer, account=admin, role=MemberRole.ADMIN
    )
    return request_verification(organizer.pk, actor=admin, form=request_form())


def test_a_new_request_gets_a_random_url_safe_token() -> None:
    first = _request()
    second = _request()

    first.refresh_from_db()
    assert len(first.domain_token) == 43
    assert set(first.domain_token) <= URLSAFE
    assert first.domain_token != second.domain_token


@pytest.fixture
def executor() -> Iterator[MigrationExecutor]:
    """A migration executor that leaves the schema at the latest migration."""
    migrator = MigrationExecutor(connection)
    yield migrator
    migrator.loader.build_graph()
    migrator.migrate(migrator.loader.graph.leaf_nodes())


def test_the_migration_fills_open_requests_only(executor: MigrationExecutor) -> None:
    open_organizer = OrganizerFactory.create()
    closed_organizer = OrganizerFactory.create()
    kept_organizer = OrganizerFactory.create()
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    executor.migrate(BEFORE_FILL)
    old_apps = executor.loader.project_state(BEFORE_FILL).apps
    old_request = old_apps.get_model("clubs", "OrganizerVerificationRequest")
    links = ["https://example.com/made-up-ladder/events"]
    old_request.objects.create(organizer_id=open_organizer.pk, event_links=links)
    old_request.objects.create(
        organizer_id=closed_organizer.pk, event_links=links, closed_at=timezone.now()
    )
    old_request.objects.create(
        organizer_id=kept_organizer.pk, event_links=links, domain_token="made-up-kept"
    )
    executor.loader.build_graph()
    executor.migrate(AFTER_FILL)

    filled = OrganizerVerificationRequest.objects.get(organizer=open_organizer)
    closed = OrganizerVerificationRequest.objects.get(organizer=closed_organizer)
    kept = OrganizerVerificationRequest.objects.get(organizer=kept_organizer)
    assert len(filled.domain_token) == 43
    assert set(filled.domain_token) <= URLSAFE
    assert closed.domain_token == ""
    assert kept.domain_token == "made-up-kept"
