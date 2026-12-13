"""What a staff save that overlaps another change may still do (#615).

A save is refused only when it would change a field that is read-only on
the stored row. One that overlaps nothing, or a review whose fields it
leaves alone, is saved with one ``admin.change`` event, and a save that
takes the row first never blocks the review for good. Made-up data only.
"""

from collections.abc import Callable
from typing import Any

import pytest

from apps.accounts import deletion
from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.audit import admin_audit
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.partners import approval
from apps.partners.models import PartnerApplication
from apps.partners.tests.admin_overlap import (
    PausedRecorder,
    approve_for_direct,
    approve_for_linking,
    approve_production,
    approved_platform,
    change_url,
    commit_before_save,
    form_data,
    in_thread,
    staff_client,
    stored_row,
    waits_on_a_lock,
)
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    reviewable_application,
)

type Build = Callable[[], PartnerApplication]
type Change = Callable[[PartnerApplication], object]

SIGN_OUT_URI = "https://other.example.com/out"


def _organizer_owned() -> PartnerApplication:
    return reviewable_application(organizer=verified_organizer())


def _delete_owner(application: PartnerApplication) -> None:
    owner = application.user
    assert owner is not None
    delete_account(owner, actor=owner)


def _admin_changes() -> int:
    return AuditEvent.objects.filter(action=AuditAction.ADMIN_CHANGE).count()


@pytest.mark.django_db
def test_a_save_that_overlaps_nothing_is_saved() -> None:
    application = reviewable_application()
    client = staff_client()
    owner = UserFactory.create(mfa=True)
    edits = {
        "name": "Made-up Other App",
        "redirect_uris": "https://other.example.com/callback",
        "client_type": PartnerApplication.CLIENT_PUBLIC,
        "user": owner.pk,
        "organizer": verified_organizer().pk,
    }

    response = client.post(
        change_url(application), {**form_data(client, application), **edits}
    )

    assert response.status_code == 302
    row = stored_row(application)
    assert row["name"] == edits["name"]
    assert row["redirect_uris"] == edits["redirect_uris"]
    assert row["client_type"] == edits["client_type"]
    assert row["user_id"] == edits["user"]
    assert row["organizer_id"] == edits["organizer"]
    assert _admin_changes() == 1


@pytest.mark.django_db
def test_an_editable_field_of_a_reviewed_application_is_saved() -> None:
    application = approved_platform()
    approve_for_direct(application)
    approve_for_linking(application)
    client = staff_client()
    data = form_data(client, application)

    response = client.post(
        change_url(application), {**data, "post_logout_redirect_uris": SIGN_OUT_URI}
    )

    assert response.status_code == 302
    assert stored_row(application)["post_logout_redirect_uris"] == SIGN_OUT_URI
    assert _admin_changes() == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("build", "review", "approved"),
    [
        pytest.param(
            approved_platform,
            approve_for_direct,
            "direct_first_approved_at",
            id="direct",
        ),
        pytest.param(
            approved_platform,
            approve_for_linking,
            "linking_first_approved_at",
            id="linking",
        ),
        pytest.param(
            reviewable_application,
            approve_production,
            "first_approved_at",
            id="production-first",
        ),
        pytest.param(
            _organizer_owned, approve_production, "approved_at", id="production-final"
        ),
    ],
)
def test_a_save_that_leaves_the_reviewed_fields_alone_is_saved(
    monkeypatch: pytest.MonkeyPatch, build: Build, review: Change, approved: str
) -> None:
    application = build()
    client = staff_client()
    data = form_data(client, application)
    commit_before_save(monkeypatch, application, lambda: review(application))

    response = client.post(
        change_url(application), {**data, "post_logout_redirect_uris": SIGN_OUT_URI}
    )

    assert response.status_code == 302
    row = stored_row(application)
    assert row["post_logout_redirect_uris"] == SIGN_OUT_URI
    assert row[approved] is not None
    assert _admin_changes() == 1


@pytest.mark.django_db
def test_a_deactivated_account_can_still_be_named_as_the_owner() -> None:
    """Only a deleted Account is refused as a new owner."""
    application = PartnerApplicationFactory.create(user=UserFactory.create())
    owner = UserFactory.create(is_active=False)
    client = staff_client()

    response = client.post(
        change_url(application), {**form_data(client, application), "user": owner.pk}
    )

    assert response.status_code == 302
    assert stored_row(application)["user_id"] == owner.pk


@pytest.mark.django_db
def test_a_name_typed_after_the_deletion_is_not_saved() -> None:
    """The name is read-only once the owner is deleted, as the purpose and
    contact are: it stays cleared."""
    application = PartnerApplicationFactory.create(user=UserFactory.create())
    client = staff_client()
    page = form_data(client, application)
    _delete_owner(application)

    response = client.post(
        change_url(application), {**page, "name": "Made-up Other App"}
    )

    assert response.status_code == 302
    assert stored_row(application)["name"] == ""
    assert "name" not in form_data(client, application)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("build", "change", "module", "field", "after"),
    [
        pytest.param(
            approved_platform,
            approve_for_direct,
            approval,
            "direct_first_approved_at",
            "Made-up Other App",
            id="direct",
        ),
        pytest.param(
            approved_platform,
            approve_for_linking,
            approval,
            "linking_first_approved_at",
            "Made-up Other App",
            id="linking",
        ),
        pytest.param(
            reviewable_application,
            approve_production,
            approval,
            "first_approved_at",
            "Made-up Other App",
            id="production",
        ),
        pytest.param(
            reviewable_application, _delete_owner, deletion, None, "", id="deletion"
        ),
    ],
)
def test_a_change_waits_for_a_save_in_flight_and_then_goes_on(
    monkeypatch: pytest.MonkeyPatch,
    build: Build,
    change: Change,
    module: Any,
    field: str | None,
    after: str,
) -> None:
    """Real locks: the save holds the row first, and neither deadlocks."""
    application = build()
    client = staff_client()
    data = {**form_data(client, application), "name": "Made-up Other App"}
    recorder = PausedRecorder()
    monkeypatch.setattr(admin_audit, "record_event", recorder)
    monkeypatch.setattr(module, "record_event", lambda **kwargs: None)
    saved: list[object] = []
    changed: list[object] = []

    saving = in_thread(
        lambda: client.post(change_url(application), data).status_code, saved
    )
    assert recorder.reached.wait(timeout=20)
    changing = in_thread(lambda: change(application), changed)
    waited = waits_on_a_lock()
    recorder.release.set()
    saving.join(timeout=30)
    changing.join(timeout=30)

    assert waited
    assert saved == [302]
    assert changed == [None]
    row = stored_row(application)
    assert row["name"] == after
    if field is not None:
        assert row[field] is not None
