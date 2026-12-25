"""Self-serve Partner Application registration (#430).

An Account with a verified login address registers an application and
gets its client secret once. The per-Account limit counts applications
that are not revoked. An optional owning Organizer must be one the
Account administers, and verified. Made-up data only.
"""

import threading
from collections.abc import Callable

import pytest
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from django.contrib.auth.hashers import check_password, identify_hasher
from django.db import connection
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import MemberRole, Organizer
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.partners.models import PartnerApplication
from apps.partners.registration import (
    ADDRESS_NOT_VERIFIED,
    LIMIT_MESSAGE,
    ORGANIZER_NOT_VERIFIED,
    ORGANIZER_UNKNOWN,
    AddressNotVerified,
    Conflict,
    InvalidOrganizer,
    InvalidRegistration,
    NotFound,
    Registration,
    register_application,
)
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import PartnerApplicationFactory
from apps.public_ids.codes import CodeType, generate

pytestmark = pytest.mark.django_db


def _account(*, mfa: bool = False, verified: bool = True) -> User:
    account: User = UserFactory.create(mfa=mfa)
    EmailAddress.objects.create(
        user=account, email=account.email, verified=verified, primary=True
    )
    return account


def _registration(**changes: object) -> Registration:
    values: dict[str, object] = {
        "name": "Made-up Partner App",
        "purpose": "Made-up purpose:\nsubmit results.",
        "requested_scope_set": ScopeSet.SUBMITTER,
        "security_contact_email": "security@example.org",
        "redirect_uris": ("https://partner.example.org/callback",),
        "organizer_code": None,
    }
    values.update(changes)
    return Registration(**values)  # type: ignore[arg-type]


def _admin_of(organizer: Organizer, account: User) -> None:
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )


def test_registration_makes_an_unapproved_client_credentials_application() -> None:
    account = _account()

    registered = register_application(actor=account, registration=_registration())

    stored = PartnerApplication.objects.get(pk=registered.application.pk)
    assert stored.user_id == account.pk
    assert stored.organizer_id is None
    assert stored.name == "Made-up Partner App"
    assert stored.purpose == "Made-up purpose:\nsubmit results."
    assert stored.requested_scope_set == ScopeSet.SUBMITTER
    assert stored.security_contact_email == "security@example.org"
    assert stored.redirect_uris == "https://partner.example.org/callback"
    assert stored.sharing_rules_accepted_at is not None
    assert stored.client_type == PartnerApplication.CLIENT_CONFIDENTIAL
    assert (
        stored.authorization_grant_type == PartnerApplication.GRANT_CLIENT_CREDENTIALS
    )
    assert stored.approved_at is None
    assert stored.scope_set == ScopeSet.NONE
    assert stored.is_sandbox is True
    assert stored.production_requested_at is None
    assert not stored.is_approved


def test_the_secret_is_returned_raw_and_stored_hashed() -> None:
    registered = register_application(actor=_account(), registration=_registration())

    stored = PartnerApplication.objects.get(pk=registered.application.pk)
    assert registered.client_secret
    assert stored.client_secret != registered.client_secret
    identify_hasher(stored.client_secret)
    assert check_password(registered.client_secret, stored.client_secret)


def test_redirect_uris_are_optional() -> None:
    registered = register_application(
        actor=_account(), registration=_registration(redirect_uris=())
    )

    assert registered.application.redirect_uris == ""


def test_an_unverified_address_is_refused_before_any_write() -> None:
    with pytest.raises(AddressNotVerified) as raised:
        register_application(
            actor=_account(verified=False), registration=_registration()
        )

    assert str(raised.value) == ADDRESS_NOT_VERIFIED
    assert not PartnerApplication.objects.exists()


def test_an_inactive_account_is_not_found() -> None:
    account = _account()
    User.objects.filter(pk=account.pk).update(is_active=False)

    with pytest.raises(NotFound):
        register_application(actor=account, registration=_registration())

    assert not PartnerApplication.objects.exists()


def test_the_limit_counts_applications_that_are_not_revoked(
    settings: Settings,
) -> None:
    settings.PARTNER_APPLICATIONS_PER_ACCOUNT = 2
    account = _account()
    register_application(actor=account, registration=_registration())
    register_application(actor=account, registration=_registration())

    with pytest.raises(Conflict) as raised:
        register_application(actor=account, registration=_registration())

    assert str(raised.value) == LIMIT_MESSAGE
    assert PartnerApplication.objects.filter(user=account).count() == 2


def test_a_revoked_application_does_not_count(settings: Settings) -> None:
    settings.PARTNER_APPLICATIONS_PER_ACCOUNT = 1
    account = _account()
    revoked = PartnerApplicationFactory.create(user=account)
    PartnerApplication.objects.filter(pk=revoked.pk).update(revoked_at=revoked.created)

    register_application(actor=account, registration=_registration())

    assert PartnerApplication.objects.filter(user=account).count() == 2


def test_the_default_limit_is_five() -> None:
    account = _account()
    for _ in range(5):
        register_application(actor=account, registration=_registration())

    with pytest.raises(Conflict):
        register_application(actor=account, registration=_registration())


def test_a_verified_organizer_the_account_administers_owns_it() -> None:
    account = _account(mfa=True)
    organizer = verified_organizer()
    _admin_of(organizer, account)

    registered = register_application(
        actor=account,
        registration=_registration(organizer_code=organizer.public_code),
    )

    assert registered.application.organizer_id == organizer.pk


def test_an_unverified_organizer_is_refused_with_its_own_text() -> None:
    account = _account(mfa=True)
    organizer = OrganizerFactory.create()
    _admin_of(organizer, account)

    with pytest.raises(InvalidOrganizer) as raised:
        register_application(
            actor=account,
            registration=_registration(organizer_code=organizer.public_code),
        )

    assert str(raised.value) == ORGANIZER_NOT_VERIFIED
    assert not PartnerApplication.objects.exists()


def _unknown_code() -> str:
    return generate(CodeType.ORGANIZER)


def _not_a_member(account: User) -> str:
    return str(verified_organizer().public_code)


def _match_manager(account: User) -> str:
    organizer = verified_organizer()
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.MATCH_MANAGER
    )
    return str(organizer.public_code)


def _admin_without_mfa(account: User) -> str:
    organizer = verified_organizer()
    _admin_of(organizer, account)
    Authenticator.objects.filter(user=account).delete()
    return str(organizer.public_code)


@pytest.mark.parametrize(
    "code",
    [
        lambda account: _unknown_code(),
        lambda account: "not-a-code",
        _not_a_member,
        _match_manager,
        _admin_without_mfa,
    ],
)
def test_an_organizer_the_account_may_not_manage_gets_one_answer(
    code: Callable[[User], str],
) -> None:
    account = _account(mfa=True)

    with pytest.raises(InvalidOrganizer) as raised:
        register_application(
            actor=account, registration=_registration(organizer_code=code(account))
        )

    assert str(raised.value) == ORGANIZER_UNKNOWN
    assert not PartnerApplication.objects.exists()


@pytest.mark.parametrize(
    "changes",
    [
        {"name": ""},
        {"name": " padded "},
        {"name": "x" * 256},
        {"purpose": ""},
        {"purpose": "x" * 1001},
        {"purpose": "bad\x00text"},
        {"requested_scope_set": ScopeSet.NONE},
        {"security_contact_email": "not-an-address"},
        {"redirect_uris": ("http://partner.example.org/callback",)},
        {"redirect_uris": ("https://partner.example.org/callback#frag",)},
        {"redirect_uris": tuple(f"https://p.example.org/{n}" for n in range(11))},
    ],
)
def test_the_service_checks_the_fields_again(changes: dict[str, object]) -> None:
    with pytest.raises(InvalidRegistration):
        register_application(actor=_account(), registration=_registration(**changes))

    assert not PartnerApplication.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_two_concurrent_registrations_cannot_pass_the_limit(
    settings: Settings,
) -> None:
    settings.PARTNER_APPLICATIONS_PER_ACCOUNT = 1
    account = _account()
    barrier = threading.Barrier(2)
    results: list[str] = []
    lock = threading.Lock()

    def run() -> None:
        try:
            barrier.wait()
            register_application(actor=account, registration=_registration())
            outcome = "ok"
        except Conflict:
            outcome = "conflict"
        finally:
            connection.close()
        with lock:
            results.append(outcome)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(results) == ["conflict", "ok"]
    assert PartnerApplication.objects.filter(user=account).count() == 1
