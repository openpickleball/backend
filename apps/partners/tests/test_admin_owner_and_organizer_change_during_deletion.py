"""A staff save that gives an application a new owner and the stored
owner's Organizer, while the stored owner is being deleted, waits for the
deletion and is then refused, never a server error (#633).

Real locks: the deletion holds the stored owner and the Organizer and
then wants the application. The new owner is not being deleted, so only
the save's hold of the Organizer, before the application, keeps it from
holding the application while it waits. Made-up data only.
"""

import pytest

from apps.accounts import deletion
from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit import admin_audit, services
from apps.clubs.models import MemberRole, Organizer
from apps.clubs.tests.factories import OrganizerFactory, OrganizerMemberFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.admin_overlap import (
    PausedRecorder,
    change_url,
    form_data,
    in_thread,
    staff_client,
    stored_row,
    waits_on_a_lock,
)
from apps.partners.tests.factories import PartnerApplicationFactory

CONTACT = "security@example.org"
PURPOSE = "Made-up purpose."


@pytest.mark.django_db(transaction=True)
def test_a_new_owner_and_the_old_owners_organizer_wait_for_its_deletion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner: User = UserFactory.create()
    organizer: Organizer = OrganizerFactory.create()
    OrganizerMemberFactory.create(
        organizer=organizer, account=owner, role=MemberRole.ADMIN
    )
    application: PartnerApplication = PartnerApplicationFactory.create(
        user=owner, purpose=PURPOSE, security_contact_email=CONTACT
    )
    new_owner: User = UserFactory.create()
    client = staff_client()
    data = {
        **form_data(client, application),
        "user": new_owner.pk,
        "organizer": organizer.pk,
    }
    # The deletion's first event is the Organizer's name removal: it holds
    # the owner and the Organizer then, and has not reached the
    # application yet.
    recorder = PausedRecorder()
    monkeypatch.setattr(deletion, "record_event", recorder)
    monkeypatch.setattr(admin_audit, "record_event", lambda **kwargs: None)
    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)
    deleted: list[object] = []
    saved: list[object] = []

    deleting = in_thread(
        lambda: delete_account(owner, actor=owner).account_kept, deleted
    )
    assert recorder.reached.wait(timeout=20)
    saving = in_thread(
        lambda: client.post(change_url(application), data).status_code, saved
    )
    waited = waits_on_a_lock()
    recorder.release.set()
    deleting.join(timeout=30)
    saving.join(timeout=30)

    assert waited
    assert deleted == [True]
    assert saved == [403]
    row = stored_row(application)
    assert row["user_id"] == owner.pk
    assert row["organizer_id"] is None
