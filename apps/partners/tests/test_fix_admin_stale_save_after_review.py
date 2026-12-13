"""A staff save that overlaps a review never changes what was reviewed (#615).

The change page decides which fields are read-only from the row it
loaded, and a full save writes every loaded field. So a review, or an
Account deletion, that committed between the form's read and its save was
overwritten: the approved name, redirect URIs, client type, owner, or
Organizer changed, and cleared personal data came back. The save is now
refused with 403 and writes nothing, whether staff edited the field or
the form only held its old value. Made-up data only.
"""

from collections.abc import Callable
from typing import Any

import pytest
from django.contrib.admin.models import LogEntry

from apps.accounts import deletion
from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.audit import admin_audit
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.partners import approval
from apps.partners.approval import revoke_application
from apps.partners.models import PartnerApplication
from apps.partners.tests.admin_overlap import (
    REASON,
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
    approve,
    reviewable_application,
    reviewer,
)

type Build = Callable[[], PartnerApplication]
type Change = Callable[[PartnerApplication], object]


def _organizer_owned() -> PartnerApplication:
    return reviewable_application(organizer=verified_organizer())


def _approved_organizer_owned() -> PartnerApplication:
    return approve(_organizer_owned())


def _direct_twice(application: PartnerApplication) -> None:
    approve_for_direct(application)
    approve_for_direct(application)


def _revoke(application: PartnerApplication) -> None:
    revoke_application(application, actor=reviewer(), reason=REASON)


def _delete_owner(application: PartnerApplication) -> None:
    owner = application.user
    assert owner is not None
    assert delete_account(owner, actor=owner).account_kept


def _new_name() -> str:
    return "Made-up Other App"


def _new_uri() -> str:
    return "https://other.example.com/callback"


def _public() -> str:
    return PartnerApplication.CLIENT_PUBLIC


def _new_owner() -> int:
    pk: int = UserFactory.create(mfa=True).pk
    return pk


def _new_organizer() -> int:
    pk: int = verified_organizer().pk
    return pk


def _no_organizer() -> str:
    return ""


def _assert_refused(
    monkeypatch: pytest.MonkeyPatch,
    application: PartnerApplication,
    meanwhile: Change,
    edits: dict[str, Any],
) -> None:
    """The save is refused and the row stays as ``meanwhile`` left it."""
    client = staff_client()
    data = {**form_data(client, application), **edits}
    commit_before_save(monkeypatch, application, lambda: meanwhile(application))
    reviewed = stored_row(application)

    response = client.post(change_url(application), data)

    assert stored_row(application) == reviewed
    assert response.status_code == 403
    assert not AuditEvent.objects.filter(action=AuditAction.ADMIN_CHANGE).exists()
    assert not LogEntry.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("build", "review", "field", "value"),
    [
        pytest.param(
            approved_platform, approve_for_direct, "name", _new_name, id="direct-first"
        ),
        pytest.param(
            approved_platform, _direct_twice, "name", _new_name, id="direct-final"
        ),
        pytest.param(
            approved_platform,
            approve_for_linking,
            "redirect_uris",
            _new_uri,
            id="linking-first-uris",
        ),
        pytest.param(
            _approved_organizer_owned,
            approve_for_linking,
            "redirect_uris",
            _new_uri,
            id="linking-final-uris",
        ),
        pytest.param(
            approved_platform,
            approve_for_linking,
            "client_type",
            _public,
            id="linking-first-client-type",
        ),
        pytest.param(
            reviewable_application,
            approve_production,
            "user",
            _new_owner,
            id="production-first-owner",
        ),
        pytest.param(
            reviewable_application,
            approve_production,
            "organizer",
            _new_organizer,
            id="production-first-organizer",
        ),
        pytest.param(
            _organizer_owned,
            approve_production,
            "user",
            _new_owner,
            id="production-final-owner",
        ),
        pytest.param(
            _organizer_owned,
            approve_production,
            "organizer",
            _no_organizer,
            id="production-final-organizer",
        ),
        pytest.param(
            reviewable_application, _revoke, "user", _new_owner, id="revoked-owner"
        ),
    ],
)
def test_an_edit_of_a_field_reviewed_meanwhile_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    build: Build,
    review: Change,
    field: str,
    value: Callable[[], Any],
) -> None:
    application = build()

    _assert_refused(
        monkeypatch,
        application,
        review,
        {field: value(), "post_logout_redirect_uris": "https://other.example.com/out"},
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("build", "review", "field", "value"),
    [
        pytest.param(
            approved_platform, approve_for_direct, "name", _new_name, id="name"
        ),
        pytest.param(
            approved_platform,
            approve_for_linking,
            "redirect_uris",
            _new_uri,
            id="redirect-uris",
        ),
        pytest.param(
            lambda: approved_platform(client_type=PartnerApplication.CLIENT_PUBLIC),
            approve_for_linking,
            "client_type",
            lambda: PartnerApplication.CLIENT_CONFIDENTIAL,
            id="client-type",
        ),
        pytest.param(
            reviewable_application, approve_production, "user_id", _new_owner, id="user"
        ),
        pytest.param(
            reviewable_application,
            _revoke,
            "organizer_id",
            _new_organizer,
            id="organizer",
        ),
    ],
)
def test_an_old_value_of_a_reviewed_field_is_never_written_back(
    monkeypatch: pytest.MonkeyPatch,
    build: Build,
    review: Change,
    field: str,
    value: Callable[[], Any],
) -> None:
    """Another save changed the field and a review then approved the new
    value; this form still holds the old one, and did not edit it."""

    def change_then_review(application: PartnerApplication) -> None:
        PartnerApplication.objects.filter(pk=application.pk).update(**{field: value()})
        review(PartnerApplication.objects.get(pk=application.pk))

    _assert_refused(monkeypatch, build(), change_then_review, {})


@pytest.mark.django_db
def test_data_a_deletion_cleared_never_comes_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = PartnerApplicationFactory.create(
        user=UserFactory.create(),
        purpose="Made-up purpose.",
        security_contact_email="security@example.org",
    )

    _assert_refused(monkeypatch, application, _delete_owner, {})
    assert stored_row(application)["name"] == ""


@pytest.mark.django_db
def test_a_name_a_deletion_cleared_never_comes_back_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no purpose or contact stored, the name is the only difference."""
    application = PartnerApplicationFactory.create(user=UserFactory.create())

    _assert_refused(monkeypatch, application, _delete_owner, {})
    assert stored_row(application)["name"] == ""


@pytest.mark.django_db
def test_an_empty_contact_is_not_filled_after_a_deletion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = PartnerApplicationFactory.create(user=UserFactory.create(), name="")

    _assert_refused(
        monkeypatch,
        application,
        _delete_owner,
        {"security_contact_email": "security@example.org"},
    )


@pytest.mark.django_db
@pytest.mark.parametrize("posted", ["", "Made-up other purpose."])
def test_registration_data_another_save_filled_is_kept(
    monkeypatch: pytest.MonkeyPatch, posted: str
) -> None:
    application = PartnerApplicationFactory.create(user=UserFactory.create())

    def fill(application: PartnerApplication) -> None:
        PartnerApplication.objects.filter(pk=application.pk).update(
            purpose="Made-up purpose."
        )

    _assert_refused(monkeypatch, application, fill, {"purpose": posted})


@pytest.mark.django_db
def test_an_application_deleted_meanwhile_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = PartnerApplicationFactory.create()
    client = staff_client()
    data = form_data(client, application)
    commit_before_save(
        monkeypatch,
        application,
        lambda: PartnerApplication.objects.filter(pk=application.pk).delete(),
    )

    assert client.post(change_url(application), data).status_code == 403
    assert not PartnerApplication.objects.filter(pk=application.pk).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("build", "review", "module", "field", "value"),
    [
        pytest.param(
            approved_platform,
            approve_for_direct,
            approval,
            "name",
            _new_name,
            id="direct",
        ),
        pytest.param(
            approved_platform,
            approve_for_linking,
            approval,
            "redirect_uris",
            _new_uri,
            id="linking",
        ),
        pytest.param(
            reviewable_application,
            approve_production,
            approval,
            "user",
            _new_owner,
            id="production",
        ),
        pytest.param(
            reviewable_application,
            _delete_owner,
            deletion,
            "name",
            _new_name,
            id="deletion",
        ),
    ],
)
def test_a_save_waits_for_a_change_in_flight_and_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    build: Build,
    review: Change,
    module: Any,
    field: str,
    value: Callable[[], Any],
) -> None:
    """Real locks: the change holds the row, the save waits, and then sees
    what the change committed."""
    application = build()
    client = staff_client()
    data = {**form_data(client, application), field: value()}
    recorder = PausedRecorder()
    monkeypatch.setattr(module, "record_event", recorder)
    monkeypatch.setattr(admin_audit, "record_event", lambda **kwargs: None)
    changed: list[object] = []
    saved: list[object] = []

    changing = in_thread(lambda: review(application), changed)
    assert recorder.reached.wait(timeout=20)
    saving = in_thread(
        lambda: client.post(change_url(application), data).status_code, saved
    )
    waited = waits_on_a_lock()
    recorder.release.set()
    changing.join(timeout=30)
    saving.join(timeout=30)

    assert waited
    assert changed == [None]
    assert saved == [403]
    assert (
        stored_row(application)[f"{field}_id" if field == "user" else field]
        != (data[field])
    )
