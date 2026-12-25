"""Remembered Log in with OPEN consent (issue #76, ADR 0116).

Approving on the consent page records a Link Consent for the Account and
the application. A later authorize request from the same Account for the
same application, asking only for scopes it allowed since the
application's current linking approval, gets its code at the authorize
step with no consent page. A new scope, a new linking approval, another
Account, another application, or a Player who may not link sends the
player to the consent page as before. Denying never changes a consent.
Made-up data only.
"""

import base64
from typing import TYPE_CHECKING, Any

import pytest
from django.conf import settings
from django.core.cache import cache
from django.db.models import QuerySet
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, get_grant_model

from apps.accounts.deletion import delete_account
from apps.audit.models import AuditAction, AuditEvent
from apps.exports.builder import build_export
from apps.partners import linking
from apps.partners.models import LinkConsent, LinkRequest, PartnerApplication
from apps.partners.scopes import CONSENT_DESCRIPTIONS, Scope
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    LINKING_SECRET,
    linking_application,
)
from apps.partners.tests.linking_flow import (
    ISSUER,
    STATE,
    approve,
    authorize_url,
    base,
    consent_handle,
    deny,
    link_request,
    pkce,
    query,
    signed_in,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

Grant = get_grant_model()
AccessToken = get_access_token_model()

PROFILE = "profile:read"
BOTH = "profile:read ratings:read"
ELIGIBILITY = "eligibility:read profile:read ratings:read"


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    cache.clear()


@pytest.fixture
def application() -> PartnerApplication:
    return linking_application()


@pytest.fixture
def player() -> Player:
    player: Player = PlayerFactory.create()
    return player


@pytest.fixture
def account(player: Player) -> "_User":
    return player.account


@pytest.fixture
def client(account: "_User") -> Client:
    return signed_in(account)


def _consent(
    client: Client, application: PartnerApplication, scope: str = BOTH
) -> None:
    """Authorize and approve on the consent page."""
    handle = consent_handle(client.get(authorize_url(application, scope=scope)))
    response = approve(client, handle)
    assert response.status_code == 200, response.content
    assert "code" in query(response.json()["redirect_to"])


def _authorize_events() -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(action=AuditAction.OAUTH_LINK_AUTHORIZE).order_by(
            "pk"
        )
    )


def _direct_code(response: Any) -> dict[str, list[str]]:
    """The parameters of a redirect straight to the application."""
    assert response.status_code == 302, response.content
    location = response["Location"]
    assert base(location) == LINKING_REDIRECT_URI
    values = query(location)
    assert set(values) == {"code", "state", "iss"}
    assert values["state"] == [STATE]
    assert values["iss"] == [ISSUER]
    return values


def _goes_to_consent(response: Any) -> str:
    assert response.status_code == 302, response.content
    assert base(response["Location"]) == settings.OAUTH_CONSENT_URL
    return consent_handle(response)


def _basic(client_id: str) -> str:
    pair = f"{client_id}:{LINKING_SECRET}".encode()
    return f"Basic {base64.b64encode(pair).decode()}"


def _exchange(application: PartnerApplication, code: str, verifier: str) -> Any:
    return Client().post(
        "/oauth/token/",
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": LINKING_REDIRECT_URI,
            "code_verifier": verifier,
        },
        headers={"Authorization": _basic(application.client_id)},
    )


def _withdraw_and_approve_again(application: PartnerApplication) -> None:
    """The application's linking approval withdrawn and given again later,
    through ``update_fields`` as the approval service writes it."""
    application.linking_approved_at = None
    application.linking_approved_by = None
    application.save(update_fields=["linking_approved_at", "linking_approved_by"])
    approver = application.user
    application.linking_approved_at = timezone.now()
    application.linking_approved_by = approver
    application.save(update_fields=["linking_approved_at", "linking_approved_by"])


# Criterion 2: approving records the consent


def test_approving_records_one_consent_with_the_scopes(
    application: PartnerApplication, client: Client, account: "_User"
) -> None:
    before = timezone.now()

    _consent(client, application)

    consent = LinkConsent.objects.get()
    assert consent.account == account
    assert consent.application == application
    assert consent.scope == BOTH
    assert consent.granted_at >= before
    assert consent.first_granted_at == consent.granted_at
    [event] = _authorize_events()
    assert event.after == {
        "client_id": application.client_id,
        "scopes": ["profile:read", "ratings:read"],
        "consent": "given",
    }


def test_no_consent_is_recorded_when_no_code_is_issued(
    application: PartnerApplication, client: Client
) -> None:
    handle = consent_handle(client.get(authorize_url(application)))
    application.linking_approved_at = None
    application.linking_approved_by = None
    application.save(update_fields=["linking_approved_at", "linking_approved_by"])

    response = approve(client, handle)

    assert "code" not in query(response.json()["redirect_to"])
    assert not LinkConsent.objects.exists()


def test_a_refused_player_records_no_consent(application: PartnerApplication) -> None:
    removed = PlayerFactory.create()
    Player.objects.filter(pk=removed.pk).update(birth_year=None, birth_month=None)
    client = signed_in(removed.account)
    handle = consent_handle(client.get(authorize_url(application)))

    assert approve(client, handle).status_code == 403
    assert not LinkConsent.objects.exists()


# Criterion 1: denying changes nothing


def test_denying_records_no_consent_and_issues_nothing(
    application: PartnerApplication, client: Client
) -> None:
    handle = consent_handle(client.get(authorize_url(application)))

    response = deny(client, handle)

    assert query(response.json()["redirect_to"])["error"] == ["access_denied"]
    assert not LinkConsent.objects.exists()
    assert not Grant.objects.exists()
    assert not AccessToken.objects.exists()


def test_denying_leaves_a_remembered_consent_unchanged(
    application: PartnerApplication, client: Client
) -> None:
    _consent(client, application, PROFILE)
    stored = LinkConsent.objects.get()
    Grant.objects.all().delete()
    handle = _goes_to_consent(client.get(authorize_url(application, scope=BOTH)))

    deny(client, handle)

    consent = LinkConsent.objects.get()
    assert consent.scope == PROFILE
    assert consent.granted_at == stored.granted_at
    assert not Grant.objects.exists()


# Criterion 3: a remembered consent skips the consent page


def test_a_remembered_consent_redirects_with_a_code_that_exchanges(
    application: PartnerApplication,
    client: Client,
    account: "_User",
    player: Player,
) -> None:
    _consent(client, application)
    stored = LinkConsent.objects.get()
    Grant.objects.all().delete()
    verifier, challenge = pkce()

    response = client.get(authorize_url(application, challenge))

    values = _direct_code(response)
    assert response["Cache-Control"] == "no-store"
    assert response["Referrer-Policy"] == "no-referrer"
    assert not LinkRequest.objects.exists()
    grant = Grant.objects.get()
    assert grant.code == values["code"][0]
    assert grant.user == account
    assert grant.scope == BOTH
    first, second = _authorize_events()
    assert first.after is not None
    assert first.after["consent"] == "given"
    assert second.actor_user_id == account.pk
    assert second.target == player
    assert second.after == {
        "client_id": application.client_id,
        "scopes": ["profile:read", "ratings:read"],
        "consent": "remembered",
    }
    consent = LinkConsent.objects.get()
    assert consent.granted_at == stored.granted_at
    assert consent.scope == BOTH

    issued = _exchange(application, values["code"][0], verifier)

    assert issued.status_code == 200, issued.content
    assert issued.json()["scope"] == BOTH
    assert AccessToken.objects.get().user == account


def test_a_subset_of_the_remembered_scopes_skips_the_consent_page(
    application: PartnerApplication, client: Client
) -> None:
    _consent(client, application)

    response = client.get(authorize_url(application, scope=PROFILE))

    _direct_code(response)
    assert Grant.objects.filter(scope=PROFILE).exists()


def test_a_remembered_request_without_state_carries_none(
    application: PartnerApplication, client: Client
) -> None:
    _consent(client, application)

    response = client.get(authorize_url(application, state=None))

    assert response.status_code == 302
    assert set(query(response["Location"])) == {"code", "iss"}


# Criterion 4: a new scope asks again, and approval stores the union


def test_a_new_scope_goes_to_the_consent_page_and_approval_adds_it(
    application: PartnerApplication, client: Client
) -> None:
    _consent(client, application, PROFILE)
    first = LinkConsent.objects.get()

    handle = _goes_to_consent(client.get(authorize_url(application, scope=BOTH)))
    approve(client, handle)

    consent = LinkConsent.objects.get()
    assert consent.scope == BOTH
    assert consent.first_granted_at == first.first_granted_at
    assert consent.granted_at > first.granted_at


def test_an_old_consent_does_not_cover_eligibility(
    application: PartnerApplication, client: Client
) -> None:
    # A link made before eligibility:read (issue #563): its consent page
    # never mentioned the age, so the player is asked.
    _consent(client, application, BOTH)
    Grant.objects.all().delete()

    handle = _goes_to_consent(client.get(authorize_url(application, scope=ELIGIBILITY)))

    assert not Grant.objects.exists()
    shown = link_request(client, handle).json()["scopes"]
    assert {
        "scope": "eligibility:read",
        "description": CONSENT_DESCRIPTIONS[Scope.ELIGIBILITY_READ],
    } in shown
    assert approve(client, handle).status_code == 200
    assert LinkConsent.objects.get().scope == ELIGIBILITY
    Grant.objects.all().delete()

    _direct_code(client.get(authorize_url(application, scope=ELIGIBILITY)))

    assert Grant.objects.get().scope == ELIGIBILITY


def test_denying_eligibility_keeps_the_old_consent(
    application: PartnerApplication, client: Client
) -> None:
    _consent(client, application, BOTH)
    handle = _goes_to_consent(client.get(authorize_url(application, scope=ELIGIBILITY)))

    deny(client, handle)

    assert LinkConsent.objects.get().scope == BOTH
    _goes_to_consent(client.get(authorize_url(application, scope=ELIGIBILITY)))


def test_approving_fewer_scopes_keeps_the_ones_already_allowed(
    application: PartnerApplication, client: Client
) -> None:
    _consent(client, application, PROFILE)
    LinkConsent.objects.update(scope="ratings:read")

    handle = _goes_to_consent(client.get(authorize_url(application, scope=BOTH)))
    approve(client, handle)

    assert LinkConsent.objects.get().scope == BOTH


# Criterion 5: a new linking approval asks every player again


def test_a_new_linking_approval_asks_again(
    application: PartnerApplication, client: Client
) -> None:
    _consent(client, application)
    _withdraw_and_approve_again(application)

    _goes_to_consent(client.get(authorize_url(application)))

    assert len(_authorize_events()) == 1


def test_consent_given_after_a_new_linking_approval_replaces_the_old_one(
    application: PartnerApplication, client: Client
) -> None:
    _consent(client, application, BOTH)
    old = LinkConsent.objects.get()
    _withdraw_and_approve_again(application)
    approved_at = application.linking_approved_at
    assert approved_at is not None
    assert LinkConsent.objects.get().granted_at < approved_at

    handle = _goes_to_consent(client.get(authorize_url(application, scope=PROFILE)))
    approve(client, handle)

    consent = LinkConsent.objects.get()
    assert consent.scope == PROFILE
    assert consent.first_granted_at > old.first_granted_at
    assert consent.first_granted_at == consent.granted_at
    _goes_to_consent(client.get(authorize_url(application, scope=BOTH)))


def test_a_consent_from_before_the_linking_approval_does_not_count(
    application: PartnerApplication, client: Client
) -> None:
    _consent(client, application)
    assert application.linking_approved_at is not None
    LinkConsent.objects.update(granted_at=application.linking_approved_at)

    _goes_to_consent(client.get(authorize_url(application)))


# Criterion 6: the Player checks still run


def test_a_player_whose_birth_data_was_removed_goes_to_the_consent_page(
    application: PartnerApplication, client: Client, player: Player
) -> None:
    _consent(client, application)
    Grant.objects.all().delete()
    Player.objects.filter(pk=player.pk).update(birth_year=None, birth_month=None)

    handle = _goes_to_consent(client.get(authorize_url(application)))

    assert not Grant.objects.exists()
    assert len(_authorize_events()) == 1
    assert approve(client, handle).status_code == 403
    assert not Grant.objects.exists()


def test_an_account_whose_player_is_gone_goes_to_the_consent_page(
    application: PartnerApplication, client: Client, player: Player
) -> None:
    _consent(client, application)
    Grant.objects.all().delete()
    Player.objects.filter(pk=player.pk).delete()

    _goes_to_consent(client.get(authorize_url(application)))

    assert not Grant.objects.exists()


def test_a_player_aged_13_to_17_skips_the_consent_page_like_an_adult(
    application: PartnerApplication,
) -> None:
    minor = PlayerFactory.create(minor=True)
    client = signed_in(minor.account)
    _consent(client, application)
    Grant.objects.all().delete()

    _direct_code(client.get(authorize_url(application)))

    assert Grant.objects.get().user == minor.account
    _given, second = _authorize_events()
    assert second.target == minor
    assert second.after is not None
    assert second.after["consent"] == "remembered"


# Criterion 7: the authorize step is otherwise unchanged


def test_a_signed_out_browser_still_goes_to_sign_in(
    application: PartnerApplication, client: Client
) -> None:
    _consent(client, application)

    response = Client().get(authorize_url(application))

    assert response.status_code == 302
    assert response["Location"].startswith(settings.OAUTH_SIGN_IN_URL)
    assert not LinkRequest.objects.exists()


def test_a_session_that_has_not_passed_two_factor_still_goes_to_sign_in(
    application: PartnerApplication,
) -> None:
    from apps.accounts.tests.factories import UserFactory

    account = PlayerFactory.create(account=UserFactory.create(mfa=True)).account
    _consent(signed_in(account), application)
    Grant.objects.all().delete()

    response = signed_in(account, mfa_passed=False).get(authorize_url(application))

    assert response.status_code == 302
    assert response["Location"].startswith(settings.OAUTH_SIGN_IN_URL)
    assert not Grant.objects.exists()


def test_an_invalid_request_is_still_refused(
    application: PartnerApplication, client: Client
) -> None:
    _consent(client, application)
    Grant.objects.all().delete()

    response = client.get(authorize_url(application, code_challenge_method="plain"))

    assert query(response["Location"])["error"] == ["invalid_request"]
    assert not Grant.objects.exists()


# Criterion 8: a consent is one Account's, for one application


def test_another_accounts_consent_does_not_count(
    application: PartnerApplication, client: Client
) -> None:
    _consent(client, application)
    other = signed_in(PlayerFactory.create().account)

    _goes_to_consent(other.get(authorize_url(application)))


def test_a_consent_for_one_application_does_not_count_for_another(
    application: PartnerApplication, client: Client
) -> None:
    _consent(client, application)
    another = linking_application()

    _goes_to_consent(client.get(authorize_url(another)))


def test_consent_covers_reads_only_the_accounts_own_record(
    application: PartnerApplication, client: Client, account: "_User"
) -> None:
    _consent(client, application, PROFILE)
    other = PlayerFactory.create().account

    assert linking.consent_covers(account, application, [PROFILE])
    assert not linking.consent_covers(account, application, [PROFILE, "ratings:read"])
    assert not linking.consent_covers(other, application, [PROFILE])
    assert not linking.consent_covers(account, application, [])


# The guards under the locks


def test_a_consent_that_stops_covering_after_the_precheck_asks_again(
    application: PartnerApplication,
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _consent(client, application)
    Grant.objects.all().delete()
    precheck = linking.consent_covers

    def covers_then_reapproved(*args: Any) -> bool:
        covered = precheck(*args)
        # A new linking approval commits right after the view's precheck.
        PartnerApplication.objects.filter(pk=application.pk).update(
            linking_approved_at=timezone.now()
        )
        return covered

    monkeypatch.setattr(linking, "consent_covers", covers_then_reapproved)

    handle = _goes_to_consent(client.get(authorize_url(application)))

    assert not Grant.objects.exists()
    assert len(_authorize_events()) == 1
    assert LinkRequest.objects.filter(handle_hash=linking.hash_handle(handle)).exists()


def test_a_consent_created_meanwhile_is_merged(
    application: PartnerApplication,
    client: Client,
    account: "_User",
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another approval by the same Account inserts the consent between
    the read and the insert: the insert fails on the unique constraint and
    the stored row gets the union."""
    handle = consent_handle(client.get(authorize_url(application, scope=PROFILE)))
    earlier = timezone.now()
    original_first = QuerySet.first
    raced: list[bool] = []

    def first(self: QuerySet[Any]) -> Any:
        if self.model is LinkConsent and not raced:
            raced.append(True)
            LinkConsent.objects.create(
                account=account,
                application=application,
                scope="ratings:read",
                first_granted_at=earlier,
                granted_at=earlier,
            )
            return None
        return original_first(self)

    monkeypatch.setattr(QuerySet, "first", first)

    assert approve(client, handle).status_code == 200

    assert raced == [True]
    consent = LinkConsent.objects.get()
    assert consent.scope == BOTH
    assert consent.first_granted_at == earlier
    assert consent.granted_at > earlier


# Criterion 9: deletion and export


def test_account_deletion_deletes_its_consents(
    application: PartnerApplication, client: Client, account: "_User"
) -> None:
    _consent(client, application)
    other = PlayerFactory.create().account
    _consent(signed_in(other), application)

    delete_account(account, actor=account)

    assert list(LinkConsent.objects.values_list("account_id", flat=True)) == [other.pk]


def test_deleting_the_application_deletes_its_consents(
    application: PartnerApplication, client: Client
) -> None:
    _consent(client, application)
    Grant.objects.all().delete()

    application.delete()

    assert not LinkConsent.objects.exists()


def test_the_export_lists_the_accounts_consents(
    application: PartnerApplication, client: Client, account: "_User"
) -> None:
    _consent(client, application, PROFILE)
    _consent(signed_in(PlayerFactory.create().account), linking_application())
    stored = LinkConsent.objects.get(account_id=account.pk)

    [item] = build_export(account).link_consents

    assert item.application == application.client_id
    assert item.scope == PROFILE
    assert item.first_granted_at == stored.first_granted_at
    assert item.granted_at == stored.granted_at
    assert str(LinkConsent.objects.get(pk=stored.pk)) == f"Link consent {stored.pk}"
