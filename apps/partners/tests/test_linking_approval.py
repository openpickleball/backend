"""The separate approval for Log in with OPEN (issue #75).

A moderator-set linking approval, at the same bar as production approval:
two different moderators for a platform, one for an Organizer-owned
application. Only ``apps.partners.approval`` writes the linking fields,
through ``update_fields``; each step records one Audit Event, and a
withdrawal ends every token the application holds for a player. Made-up
data only.
"""

import secrets
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib import admin
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages import get_messages
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from oauth2_provider.models import (
    get_access_token_model,
    get_grant_model,
    get_refresh_token_model,
)

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.matches.permissions import MODERATOR_GROUP
from apps.partners.admin import PartnerApplicationAdmin
from apps.partners.approval import (
    LINKING_FIRST_STALE,
    LINKING_NEEDS_APPROVAL,
    LINKING_NO_REDIRECT_URI,
    LINKING_NOT_CONFIDENTIAL,
    ORGANIZER_NOT_VERIFIED,
    OWNER_NOT_ORGANIZER_ADMIN,
    OWNER_PROBLEM,
    REDIRECT_NOT_HTTPS,
    REVOKED,
    SAME_MODERATOR,
    SUSPENDED,
    ApprovalOutcome,
    ApprovalRefused,
    NotAllowedToReview,
    approve_linking,
    linking_problem,
    revoke_application,
    suspend_application,
    withdraw_linking,
)
from apps.partners.models import LINKING_FIELDS, PartnerApplication
from apps.partners.scopes import LINKING_SCOPES, ScopeSet, linking_scopes_for
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approve,
    linking_application,
    review_versions,
    reviewable_application,
    reviewer,
)
from apps.partners.tests.factories import (
    approve_linking as approve_linking_for_tests,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

REASON = "Made-up linking review reason."
AccessToken = get_access_token_model()
RefreshToken = get_refresh_token_model()
Grant = get_grant_model()
CHANGELIST = "admin:partners_partnerapplication_changelist"
CHANGE = "admin:partners_partnerapplication_change"
SNAPSHOT_KEYS = {
    "linking_approved_at",
    "linking_approved_by",
    "linking_first_approved_at",
    "linking_first_approved_by",
}


def _approved(**kwargs: Any) -> PartnerApplication:
    """An application that meets the production approval rules and is
    approved (a test shortcut), ready for the linking approval."""
    application = reviewable_application(**kwargs)
    application.production_requested_at = None
    application.save(update_fields=["production_requested_at"])
    return approve(application)


@pytest.fixture
def platform() -> PartnerApplication:
    return _approved()


@pytest.fixture
def owned() -> PartnerApplication:
    return _approved(organizer=verified_organizer())


@pytest.fixture
def moderator() -> "_User":
    return reviewer()


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


def _events(application: PartnerApplication, action: str) -> list[Any]:
    return list(
        AuditEvent.objects.filter(
            target_content_type=ContentType.objects.get_for_model(PartnerApplication),
            target_object_id=str(application.pk),
            action=action,
        ).order_by("pk")
    )


def _write(application: PartnerApplication, **values: Any) -> None:
    for name, value in values.items():
        setattr(application, name, value)
    with transaction.atomic():
        application.save(update_fields=list(values))


# The fields.


def test_the_linking_fields() -> None:
    assert set(LINKING_FIELDS) == SNAPSHOT_KEYS
    for name in LINKING_FIELDS:
        assert not PartnerApplication._meta.get_field(name).editable


@pytest.mark.parametrize("name", ["linking_approved_at", "linking_first_approved_at"])
def test_a_new_application_cannot_start_with_a_linking_approval(name: str) -> None:
    with pytest.raises(ValueError, match="starts unapproved"):
        PartnerApplication.objects.create(
            name="Made-up App",
            client_secret="made-up-client-secret-for-tests-only",
            **{name: timezone.now()},
        )


def test_a_new_application_cannot_start_with_a_linking_approver() -> None:
    with pytest.raises(ValueError, match="starts unapproved"):
        PartnerApplication.objects.create(
            name="Made-up App",
            client_secret="made-up-client-secret-for-tests-only",
            linking_approved_by=UserFactory.create(),
        )


def test_a_full_save_never_writes_the_linking_fields(
    platform: PartnerApplication,
) -> None:
    stale = _stored(platform)
    approve_linking_for_tests(platform)

    stale.name = "Made-up Renamed App"
    stale.save()

    stored = _stored(platform)
    assert stored.linking_approved_at is not None
    assert stored.name == "Made-up Renamed App"


def test_a_full_save_cannot_grant_linking(platform: PartnerApplication) -> None:
    platform.linking_approved_at = timezone.now()
    platform.linking_approved_by = UserFactory.create()

    platform.save()

    assert _stored(platform).linking_approved_at is None


@pytest.mark.parametrize("prefix", ["linking_approved", "linking_first_approved"])
def test_a_half_linking_approval_is_refused(
    platform: PartnerApplication, prefix: str
) -> None:
    with pytest.raises(IntegrityError):
        _write(platform, **{f"{prefix}_at": timezone.now()})


def test_linking_needs_production_approval() -> None:
    application = PartnerApplicationFactory.create()

    with pytest.raises(IntegrityError):
        _write(
            application,
            linking_approved_at=timezone.now(),
            linking_approved_by=UserFactory.create(),
        )


def test_a_first_linking_approval_needs_production_approval() -> None:
    application = PartnerApplicationFactory.create()

    with pytest.raises(IntegrityError):
        _write(
            application,
            linking_first_approved_at=timezone.now(),
            linking_first_approved_by=UserFactory.create(),
        )


def test_a_revoked_application_keeps_no_linking_approval(
    platform: PartnerApplication,
) -> None:
    approve_linking_for_tests(platform)

    with pytest.raises(IntegrityError):
        _write(
            platform,
            revoked_at=timezone.now(),
            approved_at=None,
            approved_by=None,
            scope_set=ScopeSet.NONE,
        )


# The factory.


def test_linking_application_holds_the_linking_scopes() -> None:
    application = linking_application()

    assert application.client_type == PartnerApplication.CLIENT_CONFIDENTIAL
    assert application.is_approved
    assert linking_scopes_for(application) == LINKING_SCOPES
    assert application.redirect_uris.startswith("https://")


# Approval of an Organizer-owned application: one moderator.


def test_an_organizer_owned_application_is_linking_approved_in_one_step(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    outcome = approve_linking(owned, actor=moderator, reason=REASON)

    assert outcome == ApprovalOutcome.APPROVED
    stored = _stored(owned)
    assert stored.linking_approved_at is not None
    assert stored.linking_approved_by_id == moderator.pk
    assert linking_scopes_for(stored) == LINKING_SCOPES
    assert owned.linking_approved_at == stored.linking_approved_at
    (event,) = _events(owned, AuditAction.OAUTH_APP_LINKING_APPROVE)
    assert event.actor_user_id == moderator.pk
    assert event.reason == REASON
    assert event.after["stage"] == "single"
    assert event.before["linking_approved_at"] is None
    assert set(event.after) == {*SNAPSHOT_KEYS, "stage"}
    text = f"{event.before} {event.after}"
    assert owned.name not in text
    assert owned.security_contact_email not in text


def test_approving_again_changes_nothing(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approve_linking(owned, actor=moderator, reason=REASON)

    outcome = approve_linking(owned, actor=reviewer(), reason=REASON)

    assert outcome == ApprovalOutcome.UNCHANGED
    assert len(_events(owned, AuditAction.OAUTH_APP_LINKING_APPROVE)) == 1


# Approval of a platform: two different moderators.


def test_a_platform_needs_two_moderators(
    platform: PartnerApplication, moderator: "_User"
) -> None:
    first = approve_linking(platform, actor=moderator, reason=REASON)

    assert first == ApprovalOutcome.FIRST_RECORDED
    stored = _stored(platform)
    assert stored.linking_approved_at is None
    assert stored.linking_first_approved_by_id == moderator.pk
    assert linking_scopes_for(stored) == frozenset()

    second_moderator = reviewer()
    final = approve_linking(platform, actor=second_moderator, reason=REASON)

    assert final == ApprovalOutcome.APPROVED
    stored = _stored(platform)
    assert stored.linking_approved_by_id == second_moderator.pk
    assert stored.linking_first_approved_at is None
    assert stored.linking_first_approved_by is None
    stages = [
        event.after["stage"]
        for event in _events(platform, AuditAction.OAUTH_APP_LINKING_APPROVE)
    ]
    assert stages == ["first", "final"]


def test_the_same_moderator_cannot_approve_twice(
    platform: PartnerApplication, moderator: "_User"
) -> None:
    approve_linking(platform, actor=moderator, reason=REASON)

    with pytest.raises(NotAllowedToReview, match=SAME_MODERATOR):
        approve_linking(platform, actor=moderator, reason=REASON)

    assert _stored(platform).linking_approved_at is None
    assert len(_events(platform, AuditAction.OAUTH_APP_LINKING_APPROVE)) == 1


def test_a_first_approval_that_no_longer_counts_is_refused(
    platform: PartnerApplication, moderator: "_User"
) -> None:
    approve_linking(platform, actor=moderator, reason=REASON)
    type(moderator).objects.filter(pk=moderator.pk).update(is_active=False)

    with pytest.raises(ApprovalRefused, match=LINKING_FIRST_STALE):
        approve_linking(platform, actor=reviewer(), reason=REASON)

    assert _stored(platform).linking_approved_at is None


# Who may review.


def test_an_account_without_the_permission_is_refused(
    owned: PartnerApplication,
) -> None:
    with pytest.raises(NotAllowedToReview):
        approve_linking(
            owned, actor=UserFactory.create(mfa=True, is_staff=True), reason=REASON
        )

    assert _stored(owned).linking_approved_at is None
    assert _events(owned, AuditAction.OAUTH_APP_LINKING_APPROVE) == []


def test_the_owner_cannot_review(owned: PartnerApplication) -> None:
    owner = owned.user
    assert owner is not None
    account = reviewer()
    PartnerApplication.objects.filter(pk=owned.pk).update(user=account)

    with pytest.raises(NotAllowedToReview):
        approve_linking(owned, actor=account, reason=REASON)


def test_a_member_of_the_owning_organizer_cannot_review(
    owned: PartnerApplication,
) -> None:
    account = reviewer()
    OrganizerMemberFactory.create(organizer_id=owned.organizer_id, account=account)

    with pytest.raises(NotAllowedToReview):
        approve_linking(owned, actor=account, reason=REASON)


@pytest.mark.parametrize("reason", ["", "   ", "x" * 1001])
def test_a_reason_is_needed(
    owned: PartnerApplication, moderator: "_User", reason: str
) -> None:
    with pytest.raises(ValueError, match="Give a reason"):
        approve_linking(owned, actor=moderator, reason=reason)

    assert _stored(owned).linking_approved_at is None


# The rules.


def test_an_unapproved_application_is_refused(moderator: "_User") -> None:
    application = reviewable_application(organizer=verified_organizer())

    with pytest.raises(ApprovalRefused, match=LINKING_NEEDS_APPROVAL):
        approve_linking(application, actor=moderator, reason=REASON)


def test_a_suspended_application_is_refused(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    suspend_application(owned, actor=moderator, reason=REASON)

    with pytest.raises(ApprovalRefused, match=SUSPENDED):
        approve_linking(owned, actor=reviewer(), reason=REASON)


def test_a_revoked_application_is_refused(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    revoke_application(owned, actor=moderator, reason=REASON)

    with pytest.raises(ApprovalRefused, match=REVOKED):
        approve_linking(owned, actor=reviewer(), reason=REASON)


def test_a_public_client_is_refused(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    PartnerApplication.objects.filter(pk=owned.pk).update(
        client_type=PartnerApplication.CLIENT_PUBLIC
    )

    with pytest.raises(ApprovalRefused, match=LINKING_NOT_CONFIDENTIAL):
        approve_linking(owned, actor=moderator, reason=REASON)


@pytest.mark.parametrize(
    ("uris", "message"),
    [
        ("", LINKING_NO_REDIRECT_URI),
        ("   ", LINKING_NO_REDIRECT_URI),
        ("http://partner.example.com/callback", REDIRECT_NOT_HTTPS),
        (
            "https://partner.example.com/callback http://partner.example.com/b",
            REDIRECT_NOT_HTTPS,
        ),
    ],
)
def test_the_redirect_uris_must_be_https(
    owned: PartnerApplication, moderator: "_User", uris: str, message: str
) -> None:
    PartnerApplication.objects.filter(pk=owned.pk).update(redirect_uris=uris)

    with pytest.raises(ApprovalRefused, match=message):
        approve_linking(owned, actor=moderator, reason=REASON)


def test_an_owner_without_mfa_is_refused(
    platform: PartnerApplication, moderator: "_User"
) -> None:
    owner = platform.user
    assert owner is not None
    type(owner).objects.filter(pk=owner.pk).update(is_active=False)

    with pytest.raises(ApprovalRefused, match=OWNER_PROBLEM):
        approve_linking(platform, actor=moderator, reason=REASON)


def test_an_unverified_owning_organizer_is_refused(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    assert owned.organizer_id is not None
    Organizer.objects.filter(pk=owned.organizer_id).update(
        verified_at=None, verified_by=None
    )

    with pytest.raises(ApprovalRefused, match=ORGANIZER_NOT_VERIFIED):
        approve_linking(owned, actor=moderator, reason=REASON)


def test_an_owner_no_longer_admin_is_refused(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    owned.organizer.members.filter(account_id=owned.user_id).delete()  # type: ignore[union-attr]

    with pytest.raises(ApprovalRefused, match=OWNER_NOT_ORGANIZER_ADMIN):
        approve_linking(owned, actor=moderator, reason=REASON)


def test_linking_problem_reads_only(owned: PartnerApplication) -> None:
    assert linking_problem(owned) is None
    assert _events(owned, AuditAction.OAUTH_APP_LINKING_APPROVE) == []


# Withdrawal.


def _player_tokens(application: PartnerApplication) -> dict[str, Any]:
    """A token pair and a grant held for a player, and a client
    credentials token."""
    account = UserFactory.create()
    later = timezone.now() + timedelta(hours=1)
    access = AccessToken.objects.create(
        application=application,
        user=account,
        token="",
        token_checksum=secrets.token_hex(32),
        expires=later,
        scope="profile:read",
    )
    refresh = RefreshToken.objects.create(
        application=application,
        user=account,
        token="",
        token_checksum=secrets.token_hex(32),
        access_token=access,
    )
    grant = Grant.objects.create(
        application=application,
        user=account,
        code=secrets.token_hex(16),
        expires=later,
        redirect_uri="https://partner.example.com/callback",
        code_challenge="made-up-challenge",
        code_challenge_method="S256",
    )
    machine = AccessToken.objects.create(
        application=application,
        user=None,
        token="",
        token_checksum=secrets.token_hex(32),
        expires=later,
        scope="ratings:read",
    )
    return {"access": access, "refresh": refresh, "grant": grant, "machine": machine}


def test_withdrawal_ends_the_player_tokens(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approve_linking(owned, actor=moderator, reason=REASON)
    tokens = _player_tokens(owned)

    assert withdraw_linking(owned, actor=reviewer(), reason=REASON) is True

    stored = _stored(owned)
    assert stored.linking_approved_at is None
    assert stored.linking_approved_by is None
    assert linking_scopes_for(stored) == frozenset()
    assert not AccessToken.objects.filter(pk=tokens["access"].pk).exists()
    assert not Grant.objects.filter(pk=tokens["grant"].pk).exists()
    tokens["refresh"].refresh_from_db()
    assert tokens["refresh"].revoked is not None
    # A client credentials token has no player: it stays.
    assert AccessToken.objects.filter(pk=tokens["machine"].pk).exists()
    (event,) = _events(owned, AuditAction.OAUTH_APP_LINKING_WITHDRAW)
    assert event.after["credentials_ended"] == 3
    assert event.before["linking_approved_at"] is not None
    assert event.after["linking_approved_at"] is None
    assert set(event.after) == {*SNAPSHOT_KEYS, "credentials_ended"}


def test_withdrawal_clears_a_pending_first_approval(
    platform: PartnerApplication, moderator: "_User"
) -> None:
    approve_linking(platform, actor=moderator, reason=REASON)

    assert withdraw_linking(platform, actor=reviewer(), reason=REASON) is True

    stored = _stored(platform)
    assert stored.linking_first_approved_at is None
    (event,) = _events(platform, AuditAction.OAUTH_APP_LINKING_WITHDRAW)
    assert event.after["credentials_ended"] == 0


def test_withdrawing_nothing_records_nothing(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    assert withdraw_linking(owned, actor=moderator, reason=REASON) is False

    assert _events(owned, AuditAction.OAUTH_APP_LINKING_WITHDRAW) == []


def test_withdrawal_needs_a_reviewer(owned: PartnerApplication) -> None:
    approve_linking_for_tests(owned)

    with pytest.raises(NotAllowedToReview):
        withdraw_linking(owned, actor=UserFactory.create(mfa=True), reason=REASON)

    assert _stored(owned).linking_approved_at is not None


# Revocation clears linking; suspension ends the tokens.


def test_revocation_clears_the_linking_approval(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approve_linking(owned, actor=moderator, reason=REASON)

    revoke_application(owned, actor=reviewer(), reason=REASON)

    stored = _stored(owned)
    assert stored.linking_approved_at is None
    assert stored.linking_approved_by is None
    (event,) = _events(owned, AuditAction.OAUTH_APP_REVOKE)
    assert event.before["linking_approved_at"] is not None
    assert event.after["linking_approved_at"] is None


def test_revocation_clears_a_pending_first_linking_approval(
    platform: PartnerApplication, moderator: "_User"
) -> None:
    approve_linking(platform, actor=moderator, reason=REASON)

    revoke_application(platform, actor=reviewer(), reason=REASON)

    assert _stored(platform).linking_first_approved_at is None


def test_a_suspended_application_holds_no_linking_scope(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approve_linking(owned, actor=moderator, reason=REASON)

    suspend_application(owned, actor=reviewer(), reason=REASON)

    assert linking_scopes_for(_stored(owned)) == frozenset()


# The admin.


def _moderator_client() -> Client:
    account: _User = UserFactory.create(is_staff=True, mfa=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    client = Client()
    client.force_login(account)
    return client


def _run(
    client: Client, action: str, applications: list[PartnerApplication]
) -> list[str]:
    response = client.post(
        reverse(CHANGELIST),
        {
            "action": action,
            "_selected_action": [str(app.pk) for app in applications],
            "reason": REASON,
            **review_versions(applications),
        },
        follow=True,
    )
    assert response.status_code == 200
    return [str(message) for message in get_messages(response.wsgi_request)]


def test_the_admin_approves_and_withdraws(owned: PartnerApplication) -> None:
    client = _moderator_client()

    messages = _run(client, "approve_linking_selected", [owned])

    assert _stored(owned).linking_approved_at is not None
    assert any("approved" in message for message in messages)

    _run(_moderator_client(), "withdraw_linking_selected", [owned])

    assert _stored(owned).linking_approved_at is None


def test_the_admin_warns_by_client_id(moderator: "_User") -> None:
    application = reviewable_application(organizer=verified_organizer())

    messages = _run(_moderator_client(), "approve_linking_selected", [application])

    assert f"{application.client_id} was not changed: {LINKING_NEEDS_APPROVAL}" in (
        messages
    )
    assert application.name not in " ".join(messages)


def test_staff_without_the_permission_see_no_linking_action() -> None:
    account: _User = UserFactory.create(is_staff=True)
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="partners", codename="view_partnerapplication"
        )
    )
    client = Client()
    client.force_login(account)

    response = client.get(reverse(CHANGELIST))

    assert response.status_code == 200
    form = response.context["action_form"]
    names = (
        set() if form is None else {name for name, _ in form.fields["action"].choices}
    )
    assert not {"approve_linking_selected", "withdraw_linking_selected"} & names


def test_the_linking_state_is_read_only_with_a_check_line(
    owned: PartnerApplication,
) -> None:
    readonly = set(PartnerApplicationAdmin.readonly_fields)
    assert {*LINKING_FIELDS, "linking_check"} <= readonly
    model_admin = admin.site._registry[PartnerApplication]
    assert isinstance(model_admin, PartnerApplicationAdmin)

    assert model_admin.linking_check(owned) == "Meets the Log in with OPEN rules."
    unapproved = reviewable_application()
    assert model_admin.linking_check(unapproved) == LINKING_NEEDS_APPROVAL

    superuser = UserFactory.create(is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(superuser)
    page = client.get(reverse(CHANGE, args=[owned.pk]))
    assert page.status_code == 200
    assert "Meets the Log in with OPEN rules." in page.content.decode()
