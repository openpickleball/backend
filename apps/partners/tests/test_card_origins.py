"""An application's card origins: the sites that may frame its rating cards
(issue #717, ADR 0149).

The owner lists up to 10 exact https origins, at registration or with
``set_partner_card_origins``. They end in a ``Content-Security-Policy``
header, so one validator refuses anything that is not a plain origin.
Made-up data only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.exports.builder import build_export
from apps.partners.models import PartnerApplication
from apps.partners.registration import (
    CARD_ORIGINS_MAX,
    Conflict,
    InvalidCardOrigins,
    InvalidRegistration,
    MFANeeded,
    NotFound,
    card_origin,
    register_application,
    set_card_origins,
)
from apps.partners.tests.factories import PartnerApplicationFactory, approve
from apps.partners.tests.test_registration import _account, _registration
from config.conflicts import ConflictCode

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

BASE = "/api/v1/me/partner-applications"
UNKNOWN = "made-up-unknown-client-id"
CLUB = "https://club.example.org"
SHOP = "https://shop.example.org:8443"
TOO_MANY = [f"https://c{n}.example.org" for n in range(CARD_ORIGINS_MAX + 1)]


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        (CLUB, CLUB),
        (SHOP, SHOP),
        ("HTTPS://Club.Example.ORG", CLUB),
        ("https://club.example.org:443", CLUB),
        ("https://xn--bcher-kva.example", "https://xn--bcher-kva.example"),
        ("https://club.example.org:65535", "https://club.example.org:65535"),
    ],
)
def test_an_exact_https_origin_is_taken(given: str, kept: str) -> None:
    assert card_origin(given) == kept
    # The stored form passes the same check on its way into the header.
    assert card_origin(kept) == kept


@pytest.mark.parametrize(
    "value",
    [
        None,
        7,
        [CLUB],
        "",
        "*",
        "https:",
        "https://",
        "https://*",
        "https://*.example.org",
        "club.example.org",
        "//club.example.org",
        "http://club.example.org",
        "http://localhost:8081",
        "http://127.0.0.1:8081",
        "javascript:alert(1)",
        f"{CLUB}/",
        f"{CLUB}/page",
        f"{CLUB}?x=1",
        f"{CLUB}#x",
        "https://user@club.example.org",
        "https://user:pass@club.example.org",
        f"{CLUB}:",
        f"{CLUB}:0",
        f"{CLUB}:0443",
        f"{CLUB}:65536",
        f"{CLUB}:*",
        f"{CLUB}:\u0664\u0664\u0663",
        f"{CLUB}.",
        "https://.example.org",
        "https://club..example.org",
        "https://-club.example.org",
        "https://club-.example.org",
        "https://club_one.example.org",
        "https://[::1]",
        "https://[2001:db8::1]:8443",
        f" {CLUB}",
        f"{CLUB} ",
        f"{CLUB}\n",
        f"{CLUB}\r\nX-Header: 1",
        f"{CLUB} https://evil.example",
        f"{CLUB}; script-src *",
        f"{CLUB},https://evil.example",
        f"{CLUB}'",
        f'{CLUB}"',
        f"{CLUB}\\@evil.example",
        "https://club%2eexample.org",
        "https://b\u00fccher.example",
        # A Kelvin sign, which lowercases to an ASCII "k".
        "https://\u212aub.example.org",
        f"{CLUB}\x00",
        "https://" + "a" * 64 + ".example.org",
        "https://" + "a." * 130 + "org",
    ],
)
def test_anything_else_is_refused(value: object) -> None:
    assert card_origin(value) is None


def test_the_sandbox_takes_http_on_a_loopback_host_only() -> None:
    with override_settings(OPEN_SANDBOX=True):
        assert card_origin("http://localhost:8081") == "http://localhost:8081"
        assert card_origin("http://127.0.0.1:8081") == "http://127.0.0.1:8081"
        assert card_origin("http://localhost:80") == "http://localhost"
        assert card_origin(CLUB) == CLUB
        for refused in (
            "http://club.example.org",
            "http://localhost.example.org",
            "http://127.0.0.2",
            "http://[::1]:8081",
        ):
            assert card_origin(refused) is None


def _owned(*, mfa: bool = True, **kwargs: Any) -> PartnerApplication:
    application: PartnerApplication = PartnerApplicationFactory.create(
        user=UserFactory.create(mfa=mfa), **kwargs
    )
    return application


def _owner(application: PartnerApplication) -> User:
    owner = application.user
    assert isinstance(owner, User)
    return owner


def _stored(application: PartnerApplication) -> list[str]:
    return PartnerApplication.objects.get(pk=application.pk).card_origin_list


def _revoke(application: PartnerApplication) -> None:
    PartnerApplication.objects.filter(pk=application.pk).update(
        revoked_at=timezone.now()
    )


def _events() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=AuditAction.OAUTH_APP_CARD_ORIGINS))


def test_registration_stores_the_origins() -> None:
    given = register_application(
        actor=_account(), registration=_registration(card_origins=(CLUB, SHOP))
    )
    without = register_application(actor=_account(), registration=_registration())

    assert _stored(given.application) == [CLUB, SHOP]
    assert _stored(without.application) == []


@pytest.mark.parametrize(
    "origins",
    [
        (f"{CLUB}/",),
        ("HTTPS://club.example.org",),
        (CLUB, CLUB),
        [CLUB],
        tuple(TOO_MANY),
    ],
)
def test_both_services_check_every_origin_again(origins: Any) -> None:
    application = _owned()

    with pytest.raises(InvalidRegistration):
        register_application(
            actor=_account(), registration=_registration(card_origins=origins)
        )
    with pytest.raises(InvalidCardOrigins):
        set_card_origins(
            actor=_owner(application), client_id=application.client_id, origins=origins
        )

    assert list(PartnerApplication.objects.all()) == [application]
    assert _stored(application) == []


def test_the_owner_replaces_the_list_and_only_the_counts_are_recorded() -> None:
    application = _owned(card_origins=CLUB)
    owner = _owner(application)

    set_card_origins(actor=owner, client_id=application.client_id, origins=(SHOP, CLUB))

    assert _stored(application) == [SHOP, CLUB]
    [event] = _events()
    assert event.action == "oauth_app.card_origins"
    assert event.actor_user_id == owner.pk
    assert event.target_object_id == str(application.pk)
    assert event.before == {"card_origins": 1}
    assert event.after == {"card_origins": 2}


def test_the_same_list_again_writes_nothing() -> None:
    application = _owned(card_origins=CLUB)
    before = PartnerApplication.objects.get(pk=application.pk).updated

    set_card_origins(
        actor=_owner(application), client_id=application.client_id, origins=(CLUB,)
    )

    assert PartnerApplication.objects.get(pk=application.pk).updated == before
    assert _events() == []


def test_the_service_refuses_anyone_else_and_a_revoked_application() -> None:
    application = _owned(card_origins=CLUB)
    owner = _owner(application)
    without_mfa = _owned(mfa=False)

    def change(actor: User, client_id: str) -> None:
        set_card_origins(actor=actor, client_id=client_id, origins=())

    for actor, client_id in (
        (UserFactory.create(mfa=True), application.client_id),
        (owner, UNKNOWN),
        (owner, "a\x00b"),
    ):
        with pytest.raises(NotFound):
            change(actor, client_id)
    with pytest.raises(MFANeeded):
        change(_owner(without_mfa), without_mfa.client_id)
    _revoke(application)
    with pytest.raises(Conflict) as raised:
        change(owner, application.client_id)

    assert raised.value.code == ConflictCode.APPLICATION_REVOKED
    assert _stored(application) == [CLUB]
    assert _events() == []


def test_a_stale_save_does_not_bring_a_removed_origin_back() -> None:
    application = _owned(card_origins=CLUB)
    stale = PartnerApplication.objects.get(pk=application.pk)
    set_card_origins(
        actor=_owner(application), client_id=application.client_id, origins=()
    )

    stale.name = "Made-up New Name"
    stale.save()

    assert _stored(application) == []
    assert PartnerApplication.objects.get(pk=application.pk).name == stale.name


def _client(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _put(client: Client, client_id: str, origins: object) -> "Response":
    return client.put(
        f"{BASE}/{client_id}/card-origins",
        {"card_origins": origins},
        content_type="application/json",
    )


def test_the_operation_answers_the_application_with_its_new_list() -> None:
    application = _owned()
    client = _client(_owner(application))

    response = _put(
        client, application.client_id, ["https://Club.example.org:443", SHOP]
    )

    assert response.status_code == 200
    assert response.json()["card_origins"] == [CLUB, SHOP]
    shown = client.get(f"{BASE}/{application.client_id}")
    assert shown.json() == response.json()
    assert _put(client, application.client_id, []).json()["card_origins"] == []


def test_a_suspended_application_may_change_them() -> None:
    application = approve(_owned())
    PartnerApplication.objects.filter(pk=application.pk).update(
        suspended_at=timezone.now()
    )

    response = _put(_client(_owner(application)), application.client_id, [CLUB])

    assert response.status_code == 200
    assert _stored(application) == [CLUB]


def test_two_factor_comes_before_any_lookup() -> None:
    response = _put(_client(UserFactory.create()), UNKNOWN, [])

    assert response.status_code == 403
    assert response.json()["code"] == "mfa_required"


def test_another_accounts_and_a_revoked_application_are_refused() -> None:
    application = _owned(card_origins=CLUB)
    client = _client(_owner(application))

    others = _put(_client(UserFactory.create(mfa=True)), application.client_id, [SHOP])
    unknown = _put(client, UNKNOWN, [SHOP])
    _revoke(application)
    revoked = _put(client, application.client_id, [SHOP])

    assert (others.status_code, unknown.status_code) == (404, 404)
    assert revoked.status_code == 409
    assert revoked.json()["code"] == "application_revoked"
    assert _stored(application) == [CLUB]


@pytest.mark.parametrize(
    "value",
    [
        None,
        CLUB,
        ["https://made-up-value.example/page"],
        ["http://localhost:8081"],
        [CLUB, "https://CLUB.example.org"],
        TOO_MANY,
    ],
)
def test_a_bad_list_is_a_422_that_does_not_repeat_it(value: object) -> None:
    application = _owned()

    response = _put(_client(_owner(application)), application.client_id, value)

    assert response.status_code == 422
    [error] = response.json()["errors"]
    assert error["field"] == "body.card_origins"
    assert "made-up-value" not in response.content.decode()
    assert _stored(application) == []


def test_registration_takes_the_origins_over_the_api() -> None:
    client = _client(_account())

    def register(**more: object) -> "Response":
        body = {
            "name": "Made-up Partner App",
            "purpose": "Made-up purpose.",
            "requested_scope_set": "read_only",
            "security_contact_email": "security@example.org",
            "sharing_rules_accepted": True,
        }
        return client.post(BASE, {**body, **more}, content_type="application/json")

    assert register(card_origins=[CLUB]).json()["card_origins"] == [CLUB]
    assert register().json()["card_origins"] == []
    assert register(card_origins=["*"]).status_code == 422


def test_the_owners_data_export_holds_them() -> None:
    application = _owned(card_origins=f"{CLUB} {SHOP}")

    [row] = build_export(_owner(application)).partner_applications

    assert row.card_origins == f"{CLUB} {SHOP}"


def test_the_admin_shows_them_read_only() -> None:
    application = _owned(card_origins=CLUB)
    client = _client(UserFactory.create(is_staff=True, is_superuser=True))

    page = client.get(
        reverse("admin:partners_partnerapplication_change", args=[application.pk])
    )

    assert page.status_code == 200
    assert CLUB in page.content.decode()
    assert "card_origins" not in page.context["adminform"].form.fields
