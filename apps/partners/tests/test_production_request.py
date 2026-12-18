"""The production access request on a Partner Application (#430).

The owner, with MFA, asks for production access. The request opens
(``production_requested_at``) and records one ``oauth_app.request`` Audit
Event. It may raise the requested Scope Set to one that holds it (back to
review), never narrow it or move it sideways. Made-up data only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import MemberRole
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.partners.approval import (
    WIDER_THAN_REQUESTED,
    ApprovalRefused,
    approve_application,
)
from apps.partners.models import PartnerApplication
from apps.partners.registration import (
    ALREADY_HELD,
    NARROWER_REQUEST,
    NO_SCOPE_SET,
    REVOKED_MESSAGE,
    SUSPENDED_MESSAGE,
    Conflict,
    InvalidScopeSet,
    MFANeeded,
    NotFound,
    request_production_access,
)
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    reviewable_application,
    reviewer,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

REASON = "Made-up review reason."


def _application(
    scope_set: ScopeSet = ScopeSet.READ_ONLY, **kwargs: object
) -> PartnerApplication:
    """A registered application whose owner has MFA, with no request."""
    kwargs.setdefault("user", UserFactory.create(mfa=True))
    application = reviewable_application(
        scope_set, organizer=verified_organizer(), **kwargs
    )
    PartnerApplication.objects.filter(pk=application.pk).update(
        production_requested_at=None
    )
    return PartnerApplication.objects.get(pk=application.pk)


def _owner(application: PartnerApplication) -> "_User":
    owner = application.user
    assert owner is not None
    return owner


def _events(application: PartnerApplication) -> list[Any]:
    return list(
        AuditEvent.objects.filter(
            target_content_type=ContentType.objects.get_for_model(PartnerApplication),
            target_object_id=str(application.pk),
            action=AuditAction.OAUTH_APP_REQUEST,
        ).order_by("pk")
    )


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


def _request(
    application: PartnerApplication,
    scope_set: ScopeSet | None = None,
    actor: "_User | None" = None,
) -> bool:
    return request_production_access(
        actor=actor or _owner(application),
        client_id=application.client_id,
        requested_scope_set=scope_set,
    )


def test_the_request_opens_and_records_one_event() -> None:
    application = _application()

    assert _request(application) is True

    stored = _stored(application)
    assert stored.production_requested_at is not None
    assert stored.requested_scope_set == ScopeSet.READ_ONLY
    (event,) = _events(application)
    assert event.actor_user_id == _owner(application).pk
    assert set(event.before) == {"requested_scope_set", "production_requested_at"}
    assert set(event.after) == {"requested_scope_set", "production_requested_at"}
    assert event.before["production_requested_at"] is None
    assert event.after["production_requested_at"] is not None


def test_a_request_already_open_with_no_change_records_nothing() -> None:
    application = _application()
    _request(application)
    opened = _stored(application).production_requested_at

    assert _request(application) is False
    assert _request(application, ScopeSet.READ_ONLY) is False

    assert _stored(application).production_requested_at == opened
    assert len(_events(application)) == 1


def test_the_request_may_raise_read_only_to_submitter() -> None:
    application = _application(ScopeSet.READ_ONLY)

    assert _request(application, ScopeSet.SUBMITTER) is True

    stored = _stored(application)
    assert stored.requested_scope_set == ScopeSet.SUBMITTER
    assert stored.production_requested_at is not None
    (event,) = _events(application)
    assert event.before["requested_scope_set"] == ScopeSet.READ_ONLY
    assert event.after["requested_scope_set"] == ScopeSet.SUBMITTER


def test_raising_an_open_request_records_it() -> None:
    application = _application(ScopeSet.READ_ONLY)
    _request(application)

    assert _request(application, ScopeSet.SUBMITTER) is True

    assert len(_events(application)) == 2


def test_the_request_never_narrows() -> None:
    application = _application(ScopeSet.SUBMITTER)

    with pytest.raises(InvalidScopeSet) as raised:
        _request(application, ScopeSet.READ_ONLY)

    assert str(raised.value) == NARROWER_REQUEST
    assert _stored(application).production_requested_at is None
    assert _events(application) == []


def test_an_empty_requested_set_is_filled() -> None:
    application = _application()
    PartnerApplication.objects.filter(pk=application.pk).update(
        requested_scope_set=ScopeSet.NONE
    )

    assert _request(_stored(application), ScopeSet.READ_ONLY) is True

    assert _stored(application).requested_scope_set == ScopeSet.READ_ONLY


def test_an_empty_requested_set_needs_one() -> None:
    application = _application()
    PartnerApplication.objects.filter(pk=application.pk).update(
        requested_scope_set=ScopeSet.NONE
    )

    with pytest.raises(InvalidScopeSet) as raised:
        _request(_stored(application))

    assert str(raised.value) == NO_SCOPE_SET


def test_an_approved_application_already_holding_the_set_conflicts() -> None:
    application = _application(ScopeSet.READ_ONLY)
    _request(application)
    approve_application(
        _stored(application),
        actor=reviewer(),
        scope_set=ScopeSet.READ_ONLY,
        reason=REASON,
    )

    with pytest.raises(Conflict) as raised:
        _request(application)

    assert str(raised.value) == ALREADY_HELD
    assert _stored(application).production_requested_at is None


def test_an_approved_application_asks_to_widen() -> None:
    application = _application(ScopeSet.READ_ONLY)
    _request(application)
    approve_application(
        _stored(application),
        actor=reviewer(),
        scope_set=ScopeSet.READ_ONLY,
        reason=REASON,
    )

    assert _request(application, ScopeSet.SUBMITTER) is True

    stored = _stored(application)
    assert stored.production_requested_at is not None
    assert stored.scope_set == ScopeSet.READ_ONLY


def test_a_revoked_application_conflicts() -> None:
    application = _application()
    PartnerApplication.objects.filter(pk=application.pk).update(
        revoked_at=timezone.now()
    )

    with pytest.raises(Conflict) as raised:
        _request(application)

    assert str(raised.value) == REVOKED_MESSAGE


def test_a_suspended_application_conflicts() -> None:
    application = _application()
    _request(application)
    approve_application(
        _stored(application),
        actor=reviewer(),
        scope_set=ScopeSet.READ_ONLY,
        reason=REASON,
    )
    PartnerApplication.objects.filter(pk=application.pk).update(
        suspended_at=timezone.now()
    )

    with pytest.raises(Conflict) as raised:
        _request(application, ScopeSet.SUBMITTER)

    assert str(raised.value) == SUSPENDED_MESSAGE


def test_another_accounts_application_is_not_found() -> None:
    application = _application()

    with pytest.raises(NotFound):
        _request(application, actor=UserFactory.create(mfa=True))

    assert _stored(application).production_requested_at is None


def test_an_unknown_client_id_is_not_found() -> None:
    owner: User = UserFactory.create(mfa=True)

    with pytest.raises(NotFound):
        request_production_access(
            actor=owner, client_id="made-up-unknown", requested_scope_set=None
        )


def test_an_inactive_owner_is_not_found() -> None:
    application = _application()
    owner = _owner(application)
    User.objects.filter(pk=owner.pk).update(is_active=False)

    with pytest.raises(NotFound):
        _request(application)


def test_an_owner_without_mfa_is_refused() -> None:
    application = _application(user=UserFactory.create(mfa=False))

    with pytest.raises(MFANeeded):
        _request(application)

    assert _stored(application).production_requested_at is None
    assert _events(application) == []


def test_approval_grants_only_the_requested_set_or_narrower() -> None:
    """End to end: a read-only request cannot be approved as submitter."""
    owner: User = UserFactory.create(mfa=True)
    organizer = verified_organizer()
    OrganizerMemberFactory.create(
        organizer=organizer, account=owner, role=MemberRole.ADMIN
    )
    application = PartnerApplicationFactory.create(
        user=owner,
        organizer=organizer,
        requested_scope_set=ScopeSet.READ_ONLY,
        security_contact_email="security@example.org",
        sharing_rules_accepted_at=timezone.now(),
    )
    _request(application)

    with pytest.raises(ApprovalRefused, match=WIDER_THAN_REQUESTED):
        approve_application(
            _stored(application),
            actor=reviewer(),
            scope_set=ScopeSet.SUBMITTER,
            reason=REASON,
        )

    assert _stored(application).approved_at is None
