"""Review round 1 on Log in with OPEN (issue #75): authorize and consent.

- An application that may not link never gets an error redirected to its
  redirect URI: any Account registers one with any https URI.
- A ``state`` with a control character is refused with ``invalid_request``
  instead of failing.
- A redirect URI matches a registered one only as the exact string.
- The answer keeps the registered URI's own query exactly as registered.
- ``oauth_link.authorize`` is recorded only when a code was issued.

Made-up data only.
"""

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_grant_model

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.partners.models import LinkRequest, PartnerApplication
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    PartnerApplicationFactory,
    linking_application,
)
from apps.partners.tests.linking_flow import (
    STATE,
    approve,
    authorize_url,
    consent_handle,
    deny,
    query,
    signed_in,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Grant = get_grant_model()
EVIL = "https://evil.example.com/collect"


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    cache.clear()


def _refused_page(response: object) -> None:
    assert response.status_code == 400, response  # type: ignore[attr-defined]
    assert "Location" not in response  # type: ignore[operator]
    assert not LinkRequest.objects.exists()


# Finding 1: no open redirect through an application that may not link


def _unapproved_with(redirect_uri: str) -> PartnerApplication:
    application: PartnerApplication = PartnerApplicationFactory.create(
        redirect_uris=redirect_uri
    )
    return application


def test_an_unapproved_application_never_redirects_a_signed_out_browser() -> None:
    application = _unapproved_with(EVIL)

    _refused_page(Client().get(authorize_url(application, redirect_uri=EVIL)))


@pytest.mark.parametrize("field", ["suspended_at", "revoked_at"])
def test_a_suspended_or_revoked_application_never_redirects(field: str) -> None:
    application = linking_application()
    PartnerApplication.objects.filter(pk=application.pk).update(
        **{field: timezone.now()},
        **(
            {
                "approved_at": None,
                "approved_by": None,
                "scope_set": "",
                "linking_approved_at": None,
                "linking_approved_by": None,
            }
            if field == "revoked_at"
            else {}
        ),
    )

    _refused_page(Client().get(authorize_url(application)))


def test_an_unapproved_application_never_redirects_a_bad_scope() -> None:
    application = _unapproved_with(EVIL)

    _refused_page(
        Client().get(
            authorize_url(application, redirect_uri=EVIL, scope="matches:write")
        )
    )


# Finding 3: control characters in state


@pytest.mark.parametrize("state", ["a\x00b", "line\nbreak", "tab\there", "del\x7f"])
def test_a_state_with_a_control_character_is_refused(state: str) -> None:
    application = linking_application()
    client = signed_in(UserFactory.create())

    response = client.get(authorize_url(application, state=state))

    assert response.status_code == 302
    values = query(response["Location"])
    assert values["error"] == ["invalid_request"]
    assert not LinkRequest.objects.exists()


# Finding 5: the exact redirect URI


@pytest.mark.parametrize(
    "redirect_uri",
    [
        LINKING_REDIRECT_URI.replace("partner.example.com", "PARTNER.example.com"),
        LINKING_REDIRECT_URI.replace("partner.example.com", "Partner.Example.Com"),
        LINKING_REDIRECT_URI.replace("https://", "HTTPS://"),
        LINKING_REDIRECT_URI.replace("partner.example.com", "partner.example.com:443"),
        LINKING_REDIRECT_URI.replace("/oauth/", "/oauth/./"),
        LINKING_REDIRECT_URI.replace("/oauth/", "/%6Fauth/"),
    ],
)
def test_a_case_or_form_variant_redirect_uri_gets_a_400_page(
    redirect_uri: str,
) -> None:
    application = linking_application()
    client = signed_in(UserFactory.create())

    _refused_page(client.get(authorize_url(application, redirect_uri=redirect_uri)))


def test_approve_never_redirects_to_a_case_variant_registration() -> None:
    application = linking_application()
    player = PlayerFactory.create()
    client = signed_in(player.account)
    handle = consent_handle(client.get(authorize_url(application)))
    application.redirect_uris = LINKING_REDIRECT_URI.replace(
        "partner.example.com", "PARTNER.example.com"
    )
    application.save()

    assert approve(client, handle).status_code == 404
    assert not Grant.objects.exists()


def test_deny_never_redirects_to_a_case_variant_registration() -> None:
    application = linking_application()
    client = signed_in(PlayerFactory.create().account)
    handle = consent_handle(client.get(authorize_url(application)))
    application.redirect_uris = LINKING_REDIRECT_URI.replace(
        "partner.example.com", "PARTNER.example.com"
    )
    application.save()

    assert deny(client, handle).status_code == 404


# Finding 4: the registered query, and the event only for an issued code

WITH_QUERY = "https://partner.example.com/oauth/callback?flag&x=a%20b&iss=theirs"


def test_approve_keeps_the_registered_query_as_registered() -> None:
    application = linking_application(redirect_uris=WITH_QUERY)
    client = signed_in(PlayerFactory.create().account)
    handle = consent_handle(
        client.get(authorize_url(application, redirect_uri=WITH_QUERY))
    )

    redirect_to = approve(client, handle).json()["redirect_to"]

    assert redirect_to.startswith(f"{WITH_QUERY}&code=")
    assert f"&state={STATE}&iss=" in redirect_to


def test_deny_keeps_the_registered_query_as_registered() -> None:
    application = linking_application(redirect_uris=WITH_QUERY)
    client = signed_in(PlayerFactory.create().account)
    handle = consent_handle(
        client.get(authorize_url(application, redirect_uri=WITH_QUERY))
    )

    redirect_to = deny(client, handle).json()["redirect_to"]

    assert redirect_to.startswith(f"{WITH_QUERY}&error=access_denied&state=")


def test_an_authorize_error_keeps_the_registered_query_as_registered() -> None:
    application = linking_application(redirect_uris=WITH_QUERY)

    response = Client().get(
        authorize_url(application, redirect_uri=WITH_QUERY, scope="matches:write")
    )

    assert response.status_code == 302
    assert response["Location"].startswith(f"{WITH_QUERY}&error=invalid_scope")


def test_no_event_for_an_error_at_a_uri_with_its_own_code_parameter() -> None:
    registered = "https://partner.example.com/oauth/callback?code=theirs"
    application = linking_application(redirect_uris=registered)
    player = PlayerFactory.create()
    client = signed_in(player.account)
    handle = consent_handle(
        client.get(authorize_url(application, redirect_uri=registered))
    )
    application.linking_approved_at = None
    application.linking_approved_by = None
    application.save(update_fields=["linking_approved_at", "linking_approved_by"])

    response = approve(client, handle)

    assert response.status_code == 200
    assert "error=unauthorized_client" in response.json()["redirect_to"]
    assert not Grant.objects.exists()
    assert not AuditEvent.objects.filter(
        action=AuditAction.OAUTH_LINK_AUTHORIZE
    ).exists()
