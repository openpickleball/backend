"""A close never deletes a grant that staff moved to another Organizer
while it ran (#889 review).

The close reads its Organizer's grants, then waits for the first one's row
lock. Staff move the second to another Organizer and commit. When the close
goes on, that grant is no longer its own. Real transactions on three
connections. Made-up data only.
"""

import threading
from collections.abc import Callable
from typing import Any

import pytest
from django.db import connection, transaction

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.access import AuditedAccessModel, save_access_row
from apps.audit.models import AuditEvent
from apps.clubs.models import ClubOrganizerGrant, MemberRole, Organizer
from apps.clubs.self_service import close_organizer
from apps.clubs.tests.factories import (
    ClubOrganizerGrantFactory,
    OrganizerFactory,
    OrganizerMemberFactory,
)
from apps.clubs.tests.locks import WAIT_SECONDS, wait_until_blocked_by_this_connection
from apps.partners.models import OrganizerApplicationGrant
from apps.partners.tests.factories import OrganizerApplicationGrantFactory

pytestmark = pytest.mark.django_db(transaction=True)


def _start(change: Callable[[], object], failures: list[Exception]) -> threading.Thread:
    """Run ``change`` on a connection of its own."""

    def run() -> None:
        try:
            change()
        except Exception as error:
            failures.append(error)
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    thread.start()
    return thread


@pytest.mark.parametrize(
    ("model", "factory"),
    [
        (ClubOrganizerGrant, ClubOrganizerGrantFactory),
        (OrganizerApplicationGrant, OrganizerApplicationGrantFactory),
    ],
)
def test_a_grant_moved_during_a_close_stays_with_its_new_organizer(
    model: type[AuditedAccessModel], factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The audit table refuses the teardown's flush once it has a row.
    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(
        AuditEvent.objects, "create", lambda **values: recorded.append(values)
    )
    organizer: Organizer = OrganizerFactory.create()
    new: Organizer = OrganizerFactory.create()
    admin: User = UserFactory.create()
    OrganizerMemberFactory.create(
        organizer=organizer, account=admin, role=MemberRole.ADMIN
    )
    first = factory.create(organizer=organizer)
    moved = factory.create(organizer=organizer)
    assert first.pk < moved.pk
    moved.organizer = new
    failures: list[Exception] = []
    threads: list[threading.Thread] = []

    try:
        with transaction.atomic():
            model._base_manager.select_for_update(of=("self",)).get(pk=first.pk)
            threads.append(
                _start(lambda: close_organizer(organizer.pk, actor=admin), failures)
            )
            wait_until_blocked_by_this_connection()
            move = _start(lambda: save_access_row(moved, actor=None), failures)
            threads.append(move)
            # Committed while the close still waits for the first grant.
            move.join(timeout=WAIT_SECONDS)
            assert not move.is_alive()
    finally:
        for thread in threads:
            thread.join(timeout=WAIT_SECONDS)

    assert failures == []
    organizer.refresh_from_db()
    assert organizer.is_closed
    kept = [row.audit_values()["organizer"] for row in model._base_manager.all()]
    assert kept == [new.public_code]
    removed = [
        event["target_object_id"]
        for event in recorded
        if event["action"] == model.AUDIT_REMOVE
    ]
    assert removed == [str(first.pk)]
