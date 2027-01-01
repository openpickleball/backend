"""A player's linked apps: the list and removing one (issue #77, ADR 0117).

``apps.partners.linked_apps.linked_apps`` lists every Partner Application
an Account has a Link Consent for, a live player token from, or an
``oauth_linked`` platform player link with. ``revoke_linked_app`` ends all
of it for one application in one transaction and records
``oauth_link.revoke``. Tokens come from the real Log in with OPEN flow
(``linking_flow.player_tokens``). Made-up data only.
"""

import secrets
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.conf import settings
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import (
    get_access_token_model,
    get_device_grant_model,
    get_grant_model,
    get_id_token_model,
    get_refresh_token_model,
)

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import OrganizerFactory
from apps.exports.builder import build_export
from apps.partners import linked_apps
from apps.partners.models import LinkConsent, LinkRequest, PartnerApplication
from apps.partners.tests.factories import approved_application, linking_application
from apps.partners.tests.linking_flow import (
    approve,
    approved_code,
    authorize_url,
    base,
    consent_handle,
    exchange,
    pkce,
    player_tokens,
    query,
    refresh,
    signed_in,
)
from apps.platform_links.models import LinkSource, PlatformPlayerLink
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()
RefreshToken = get_refresh_token_model()
Grant = get_grant_model()
IDToken = get_id_token_model()
DeviceGrant = get_device_grant_model()

PLATFORM_ID = "made-up-platform-player-7"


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


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _set_link(token: str, platform_id: str = PLATFORM_ID) -> Any:
    return Client().put(
        "/api/v1/me/platform-link",
        {"platform_player_id": platform_id},
        content_type="application/json",
        headers=_bearer(token),
    )


def _token_row(
    application: PartnerApplication,
    account: "_User | None",
    *,
    scope: str = "ratings:read",
    expires_in: timedelta = timedelta(hours=1),
    with_refresh: bool = False,
    revoked: bool = False,
) -> Any:
    access = AccessToken.objects.create(
        application=application,
        user=account,
        token="",
        token_checksum=secrets.token_hex(32),
        expires=timezone.now() + expires_in,
        scope=scope,
    )
    if with_refresh:
        RefreshToken.objects.create(
            application=application,
            user=account,
            token="",
            token_checksum=secrets.token_hex(32),
            access_token=access,
            revoked=timezone.now() if revoked else None,
        )
    return access


def _consent(
    account: "_User", application: PartnerApplication, scope: str = "profile:read"
) -> LinkConsent:
    now = timezone.now()
    consent: LinkConsent = LinkConsent.objects.create(
        account=account,
        application=application,
        scope=scope,
        first_granted_at=now,
        granted_at=now,
    )
    return consent


def _oauth_link(
    application: PartnerApplication, player: Player, platform_id: str = PLATFORM_ID
) -> PlatformPlayerLink:
    link: PlatformPlayerLink = PlatformPlayerLink.objects.create(
        application=application,
        platform_player_id=platform_id,
        player=player,
        source=LinkSource.OAUTH_LINKED,
        confirmed_by=player.account,
        confirmed_at=timezone.now(),
    )
    return link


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


def _apps(account: "_User") -> list[str]:
    return [item.application for item in linked_apps.linked_apps(account)]


# The list.


def test_an_app_linked_through_the_flow_is_listed(
    application: PartnerApplication, account: "_User"
) -> None:
    player_tokens(application, account)

    [item] = linked_apps.linked_apps(account)

    consent = LinkConsent.objects.get(account_id=account.pk)
    newest = max(
        [
            *AccessToken.objects.filter(user_id=account.pk).values_list(
                "created", flat=True
            ),
            *RefreshToken.objects.filter(user_id=account.pk).values_list(
                "created", flat=True
            ),
        ]
    )
    assert item.application == application.client_id
    assert item.name == application.name
    assert item.owner_organizer is None
    assert item.owner_name is None
    assert item.scopes == ["profile:read", "ratings:read"]
    assert item.linked_at == consent.first_granted_at
    assert item.last_used_at == newest


def test_an_owning_organizer_is_named(account: "_User") -> None:
    organizer = OrganizerFactory.create()
    application = linking_application(organizer=organizer)
    _consent(account, application)

    [item] = linked_apps.linked_apps(account)

    assert item.owner_organizer == organizer.public_code
    assert item.owner_name == organizer.name


def test_a_consent_alone_lists_the_app_with_its_scopes(
    application: PartnerApplication, account: "_User"
) -> None:
    consent = _consent(account, application, "profile:read ratings:read")

    [item] = linked_apps.linked_apps(account)

    assert item.scopes == ["profile:read", "ratings:read"]
    assert item.linked_at == consent.first_granted_at
    assert item.last_used_at is None


def test_a_consent_wider_than_its_live_token_shows_the_consents_scopes(
    application: PartnerApplication, account: "_User"
) -> None:
    _consent(account, application, "profile:read ratings:read")
    _token_row(application, account, scope="profile:read")

    [item] = linked_apps.linked_apps(account)

    assert item.scopes == ["profile:read", "ratings:read"]


def test_an_ended_tokens_scope_is_not_shown_beside_a_consent(
    application: PartnerApplication, account: "_User"
) -> None:
    _consent(account, application, "profile:read")
    _token_row(
        application,
        account,
        scope="profile:read ratings:read",
        expires_in=timedelta(hours=-1),
    )

    [item] = linked_apps.linked_apps(account)

    assert item.scopes == ["profile:read"]


def test_a_live_token_alone_lists_the_app_with_the_tokens_scopes(
    application: PartnerApplication, account: "_User"
) -> None:
    access = _token_row(application, account, scope="ratings:read")

    [item] = linked_apps.linked_apps(account)

    assert item.scopes == ["ratings:read"]
    assert item.linked_at == access.created
    assert item.last_used_at == access.created


def test_a_narrower_consent_does_not_hide_a_live_tokens_scope(
    application: PartnerApplication, account: "_User"
) -> None:
    # Issue #611: a consent page made before the current linking approval
    # issues a code and records no consent (ADR 0116). A later, narrower
    # consent must not hide the wider scope of the token from that code.
    client = signed_in(account)
    verifier, challenge = pkce()
    handle = consent_handle(
        client.get(
            authorize_url(application, challenge, scope="profile:read ratings:read")
        )
    )
    _withdraw_and_approve_again(application)
    approved = approve(client, handle)
    assert approved.status_code == 200, approved.content
    code = query(approved.json()["redirect_to"])["code"][0]
    assert not LinkConsent.objects.filter(account_id=account.pk).exists()
    issued = exchange(application, code, verifier)
    assert issued.status_code == 200, issued.content

    player_tokens(application, account, scope="profile:read")

    consent = LinkConsent.objects.get(account_id=account.pk)
    assert consent.scope == "profile:read"
    [item] = linked_apps.linked_apps(account)
    assert item.scopes == ["profile:read", "ratings:read"]


def test_a_live_refresh_token_counts_after_its_access_token_expired(
    application: PartnerApplication, account: "_User"
) -> None:
    _token_row(application, account, expires_in=timedelta(hours=-1), with_refresh=True)

    assert _apps(account) == [application.client_id]


def test_ended_tokens_alone_do_not_list_the_app(
    application: PartnerApplication, account: "_User"
) -> None:
    _token_row(application, account, expires_in=timedelta(hours=-1))
    _token_row(
        application,
        account,
        expires_in=timedelta(hours=-1),
        with_refresh=True,
        revoked=True,
    )

    assert _apps(account) == []


def test_a_players_own_link_alone_lists_the_app(
    application: PartnerApplication, player: Player, account: "_User"
) -> None:
    link = _oauth_link(application, player)

    [item] = linked_apps.linked_apps(account)

    assert item.application == application.client_id
    assert item.scopes == []
    assert item.linked_at == link.created_at


def test_an_organizers_link_does_not_list_the_app(
    application: PartnerApplication, player: Player, account: "_User"
) -> None:
    organizer = OrganizerFactory.create()
    PlatformPlayerLink.objects.create(
        application=application,
        organizer=organizer,
        platform_player_id=PLATFORM_ID,
        player=player,
        source=LinkSource.ORGANIZER_CONFIRMED,
    )

    assert _apps(account) == []


def test_client_credentials_tokens_and_other_accounts_are_left_out(
    application: PartnerApplication, account: "_User"
) -> None:
    _token_row(application, None)
    other = PlayerFactory.create().account
    _consent(other, application)
    _token_row(linking_application(), other)
    linking_application()

    assert _apps(account) == []


def test_another_accounts_use_of_the_same_app_changes_nothing(
    application: PartnerApplication, account: "_User"
) -> None:
    """The other Account linked the app earlier, with more scopes, used it
    later, and linked a second app."""
    _token_row(application, account, with_refresh=True)
    before = linked_apps.linked_apps(account)
    assert [item.application for item in before] == [application.client_id]
    player = PlayerFactory.create()
    other, theirs = player.account, linking_application()
    now = timezone.now()

    earlier = _token_row(application, other, scope="profile:read")
    AccessToken.objects.filter(pk=earlier.pk).update(created=now - timedelta(days=9))
    _token_row(application, other, with_refresh=True)
    AccessToken.objects.filter(user=other).exclude(pk=earlier.pk).update(
        created=now + timedelta(minutes=5)
    )
    RefreshToken.objects.filter(user=other).update(created=now + timedelta(minutes=9))
    Grant.objects.create(
        application=application,
        user=other,
        code=secrets.token_hex(16),
        expires=now + timedelta(minutes=1),
        redirect_uri="https://platform.example.org/made-up",
        scope="eligibility:read",
    )
    _oauth_link(theirs, player)

    assert linked_apps.linked_apps(account) == before
    assert {item.application for item in linked_apps.linked_apps(other)} == {
        application.client_id,
        theirs.client_id,
    }


def test_apps_are_sorted_oldest_first(account: "_User") -> None:
    first, second, third = (linking_application() for _ in range(3))
    _consent(account, second)
    _consent(account, third)
    _consent(account, first)
    LinkConsent.objects.filter(application=third).update(
        first_granted_at=timezone.now() - timedelta(days=3)
    )

    assert _apps(account) == [
        third.client_id,
        second.client_id,
        first.client_id,
    ]


def test_an_account_without_a_player_lists_its_tokens() -> None:
    account = UserFactory.create()
    application = linking_application()
    _token_row(application, account)

    assert _apps(account) == [application.client_id]


# Removing one.


def test_removing_an_app_ends_its_tokens_consent_and_link(
    application: PartnerApplication, player: Player, account: "_User"
) -> None:
    tokens = player_tokens(application, account)
    assert _set_link(tokens["access_token"]).status_code == 201

    linked_apps.revoke_linked_app(account, application.client_id)

    assert not AccessToken.objects.filter(user_id=account.pk).exists()
    assert not RefreshToken.objects.filter(
        user_id=account.pk, revoked__isnull=True
    ).exists()
    assert RefreshToken.objects.filter(user_id=account.pk).exists()
    assert not LinkConsent.objects.filter(account_id=account.pk).exists()
    assert not PlatformPlayerLink.objects.filter(player=player).exists()
    assert _apps(account) == []


def test_after_removing_the_old_tokens_fail(
    application: PartnerApplication, account: "_User"
) -> None:
    tokens = player_tokens(application, account)
    assert (
        Client().get("/api/v1/me", headers=_bearer(tokens["access_token"])).status_code
        == 200
    )

    linked_apps.revoke_linked_app(account, application.client_id)

    response = Client().get("/api/v1/me", headers=_bearer(tokens["access_token"]))
    assert response.status_code == 401
    refreshed = refresh(application, tokens["refresh_token"])
    assert refreshed.status_code == 400
    assert refreshed.json()["error"] == "invalid_grant"
    assert not AccessToken.objects.filter(user_id=account.pk).exists()


def test_after_removing_an_unexchanged_code_fails(
    application: PartnerApplication, account: "_User"
) -> None:
    player_tokens(application, account)
    code, verifier = approved_code(signed_in(account), application)

    linked_apps.revoke_linked_app(account, application.client_id)

    response = exchange(application, code, verifier)
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_after_removing_the_next_request_asks_again(
    application: PartnerApplication, account: "_User"
) -> None:
    player_tokens(application, account)
    client = signed_in(account)
    remembered = client.get(authorize_url(application))
    assert base(remembered["Location"]) != settings.OAUTH_CONSENT_URL

    linked_apps.revoke_linked_app(account, application.client_id)

    again = client.get(authorize_url(application))
    assert base(again["Location"]) == settings.OAUTH_CONSENT_URL


def test_removing_deletes_pending_requests_for_that_app_only(
    application: PartnerApplication, account: "_User"
) -> None:
    player_tokens(application, account)
    other = linking_application()
    client = signed_in(account)
    LinkRequest.objects.all().delete()
    LinkConsent.objects.filter(application=application).delete()
    for target in (application, other):
        response = client.get(authorize_url(target))
        assert base(response["Location"]) == settings.OAUTH_CONSENT_URL

    linked_apps.revoke_linked_app(account, application.client_id)

    assert list(LinkRequest.objects.values_list("application_id", flat=True)) == [
        other.pk
    ]


def test_removing_leaves_other_players_and_client_credentials(
    application: PartnerApplication, account: "_User"
) -> None:
    other = PlayerFactory.create().account
    other_tokens = player_tokens(application, other)
    player_tokens(application, account)
    machine = _token_row(application, None)

    linked_apps.revoke_linked_app(account, application.client_id)

    assert AccessToken.objects.filter(pk=machine.pk).exists()
    assert LinkConsent.objects.filter(account_id=other.pk).exists()
    response = Client().get("/api/v1/me", headers=_bearer(other_tokens["access_token"]))
    assert response.status_code == 200
    assert refresh(application, other_tokens["refresh_token"]).status_code == 200


def test_removing_leaves_the_accounts_other_apps(
    application: PartnerApplication, account: "_User"
) -> None:
    other = linking_application()
    player_tokens(application, account)
    kept = player_tokens(other, account)

    linked_apps.revoke_linked_app(account, application.client_id)

    assert _apps(account) == [other.client_id]
    response = Client().get("/api/v1/me", headers=_bearer(kept["access_token"]))
    assert response.status_code == 200


def test_removing_ends_grants_id_tokens_and_device_grants(
    application: PartnerApplication, account: "_User"
) -> None:
    later = timezone.now() + timedelta(hours=1)
    _consent(account, application)
    IDToken.objects.create(application=application, user=account, expires=later)
    Grant.objects.create(
        application=application,
        user=account,
        code=secrets.token_hex(16),
        expires=later,
        redirect_uri="https://partner.example.com/oauth/callback",
    )
    DeviceGrant.objects.create(
        client_id=application.client_id,
        user=account,
        device_code=secrets.token_hex(16),
        user_code=secrets.token_hex(4),
        expires=later,
    )
    other = UserFactory.create()
    kept = DeviceGrant.objects.create(
        client_id=application.client_id,
        user=other,
        device_code=secrets.token_hex(16),
        user_code=secrets.token_hex(4),
        expires=later,
    )

    linked_apps.revoke_linked_app(account, application.client_id)

    assert not IDToken.objects.filter(user_id=account.pk).exists()
    assert not Grant.objects.filter(user_id=account.pk).exists()
    assert list(DeviceGrant.objects.values_list("pk", flat=True)) == [kept.pk]


def test_removing_records_events_without_the_platform_id(
    application: PartnerApplication, player: Player, account: "_User"
) -> None:
    tokens = player_tokens(application, account)
    assert _set_link(tokens["access_token"]).status_code == 201

    linked_apps.revoke_linked_app(account, application.client_id)

    removed = AuditEvent.objects.get(action=AuditAction.PLATFORM_PLAYER_LINK_REMOVE)
    assert removed.actor_user_id == account.pk
    assert removed.target_object_id == str(player.pk)
    assert removed.before == {
        "application": application.client_id,
        "organizer": None,
        "source": LinkSource.OAUTH_LINKED,
        "confirmed": True,
    }
    assert removed.after is None
    event = AuditEvent.objects.get(action=AuditAction.OAUTH_LINK_REVOKE)
    assert event.actor_user_id == account.pk
    assert event.target_object_id == str(player.pk)
    assert event.before == {
        "client_id": application.client_id,
        "scopes": ["profile:read", "ratings:read"],
    }
    assert event.after is not None
    assert event.after["client_id"] == application.client_id
    assert event.after["credentials_ended"] >= 2
    for row in AuditEvent.objects.all():
        assert PLATFORM_ID not in str(row.before)
        assert PLATFORM_ID not in str(row.after)


def test_removing_without_a_player_targets_the_account() -> None:
    account = UserFactory.create()
    application = linking_application()
    _token_row(application, account)

    linked_apps.revoke_linked_app(account, application.client_id)

    event = AuditEvent.objects.get(action=AuditAction.OAUTH_LINK_REVOKE)
    assert event.target_object_id == str(account.pk)
    assert event.before == {"client_id": application.client_id, "scopes": []}


def test_removing_leaves_superseded_organizer_links_as_they_are(
    application: PartnerApplication, account: "_User"
) -> None:
    organizer = OrganizerFactory.create()
    member = UserFactory.create()
    elsewhere = PlayerFactory.create()
    organizer_link = PlatformPlayerLink.objects.create(
        application=application,
        organizer=organizer,
        platform_player_id=PLATFORM_ID,
        player=elsewhere,
        source=LinkSource.ORGANIZER_CONFIRMED,
        confirmed_by=member,
        confirmed_at=timezone.now(),
    )
    tokens = player_tokens(application, account)
    assert _set_link(tokens["access_token"]).status_code == 201
    organizer_link.refresh_from_db()
    superseded_at = organizer_link.superseded_at
    assert superseded_at is not None

    linked_apps.revoke_linked_app(account, application.client_id)

    organizer_link.refresh_from_db()
    assert organizer_link.superseded_at == superseded_at
    assert not PlatformPlayerLink.objects.filter(
        source=LinkSource.OAUTH_LINKED
    ).exists()


@pytest.mark.parametrize("client_id", ["", "x" * 256, "bad\x00id", "unknown-client"])
def test_an_unknown_or_malformed_client_id_is_not_found(
    account: "_User", client_id: str
) -> None:
    with pytest.raises(linked_apps.LinkedAppNotFound):
        linked_apps.revoke_linked_app(account, client_id)


def test_an_app_not_linked_to_the_account_is_not_found(
    application: PartnerApplication, account: "_User"
) -> None:
    other = PlayerFactory.create().account
    player_tokens(application, other)
    _token_row(application, None)

    with pytest.raises(linked_apps.LinkedAppNotFound):
        linked_apps.revoke_linked_app(account, application.client_id)

    assert LinkConsent.objects.filter(account_id=other.pk).exists()
    assert not AuditEvent.objects.filter(action=AuditAction.OAUTH_LINK_REVOKE).exists()


def test_removing_twice_is_not_found_the_second_time(
    application: PartnerApplication, account: "_User"
) -> None:
    player_tokens(application, account)
    linked_apps.revoke_linked_app(account, application.client_id)

    with pytest.raises(linked_apps.LinkedAppNotFound):
        linked_apps.revoke_linked_app(account, application.client_id)

    assert AuditEvent.objects.filter(action=AuditAction.OAUTH_LINK_REVOKE).count() == 1


def test_an_inactive_account_is_not_found(
    application: PartnerApplication, account: "_User"
) -> None:
    _consent(account, application)
    type(account).objects.filter(pk=account.pk).update(is_active=False)

    with pytest.raises(linked_apps.LinkedAppNotFound):
        linked_apps.revoke_linked_app(account, application.client_id)

    assert LinkConsent.objects.filter(account_id=account.pk).exists()


def test_a_client_credentials_only_app_is_not_linked(account: "_User") -> None:
    application = approved_application()
    _token_row(application, None)

    with pytest.raises(linked_apps.LinkedAppNotFound):
        linked_apps.revoke_linked_app(account, application.client_id)


# The data export.


def test_the_export_lists_linked_apps(
    application: PartnerApplication, account: "_User"
) -> None:
    player_tokens(application, account)
    _consent(PlayerFactory.create().account, linking_application())
    [listed] = linked_apps.linked_apps(account)

    [item] = build_export(account).linked_apps

    assert item.application == application.client_id
    assert item.name == application.name
    assert item.scope == "profile:read ratings:read"
    assert item.linked_at == listed.linked_at
    assert item.last_used_at == listed.last_used_at
