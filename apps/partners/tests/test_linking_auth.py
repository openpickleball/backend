"""PartnerAuth for tokens issued for a player (issue #75).

A token with an Account holds only the linking scopes its application
holds now (``linking_scopes_for``), whatever else it names and whatever
the Scope Set holds. A token without one follows the Scope Set as
before. A player token of an application that is no longer a
confidential client is refused. Tokens are made up.
"""

import secrets
from datetime import timedelta
from typing import Any

import pytest
from django.http import HttpRequest
from django.test import RequestFactory
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.tests.factories import UserFactory
from apps.partners.auth import InsufficientScope, PartnerAuth, challenge_for
from apps.partners.models import PartnerApplication
from apps.partners.scopes import Scope, ScopeSet
from apps.partners.tests.factories import approved_application, linking_application

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()


def _token(application: PartnerApplication, scope: str, *, user: Any) -> Any:
    token = AccessToken(
        application=application,
        user=user,
        scope=scope,
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, secrets.token_urlsafe(32))
    token.save()
    return AccessToken.objects.select_related("application", "user").get(pk=token.pk)


def _request() -> HttpRequest:
    return RequestFactory().get("/made-up")


def test_a_player_token_reaches_a_linking_scope() -> None:
    account = UserFactory.create()
    token = _token(linking_application(), "profile:read", user=account)
    request = _request()

    assert PartnerAuth(scopes=[Scope.PROFILE_READ]).authenticate(request, token)
    assert request.user == account


def test_a_read_only_platform_player_token_reaches_profile_read() -> None:
    application = linking_application(scope_set=ScopeSet.READ_ONLY)
    token = _token(application, "profile:read", user=UserFactory.create())

    assert PartnerAuth(scopes=[Scope.PROFILE_READ]).authenticate(_request(), token)


@pytest.mark.parametrize(
    "scope", [Scope.MATCHES_WRITE, Scope.MATCHES_READ, Scope.WEBHOOKS_MANAGE]
)
def test_a_player_token_never_reaches_a_scope_outside_the_linking_scopes(
    scope: Scope,
) -> None:
    application = linking_application(scope_set=ScopeSet.SUBMITTER)
    token = _token(application, f"profile:read {scope}", user=UserFactory.create())

    with pytest.raises(InsufficientScope):
        PartnerAuth(scopes=[scope]).authenticate(_request(), token)


def test_a_player_token_of_an_application_without_linking_reaches_nothing() -> None:
    token = _token(approved_application(), "ratings:read", user=UserFactory.create())

    with pytest.raises(InsufficientScope):
        PartnerAuth(scopes=[Scope.RATINGS_READ]).authenticate(_request(), token)


def test_a_player_token_stops_when_linking_is_withdrawn() -> None:
    application = linking_application()
    token = _token(application, "profile:read", user=UserFactory.create())
    PartnerApplication.objects.filter(pk=application.pk).update(
        linking_approved_at=None, linking_approved_by=None
    )
    token = AccessToken.objects.select_related("application").get(pk=token.pk)

    with pytest.raises(InsufficientScope):
        PartnerAuth(scopes=[Scope.PROFILE_READ]).authenticate(_request(), token)


def test_a_player_token_of_a_public_client_is_refused() -> None:
    application = linking_application()
    token = _token(application, "profile:read", user=UserFactory.create())
    PartnerApplication.objects.filter(pk=application.pk).update(
        client_type=PartnerApplication.CLIENT_PUBLIC
    )
    token = AccessToken.objects.select_related("application").get(pk=token.pk)
    request = _request()

    assert PartnerAuth(scopes=[Scope.PROFILE_READ]).authenticate(request, token) is None
    assert challenge_for(request) == 'Bearer realm="OPEN", error="invalid_token"'


def test_a_client_credentials_token_still_follows_the_scope_set() -> None:
    application = linking_application(scope_set=ScopeSet.SUBMITTER)
    token = _token(application, "matches:write", user=None)

    assert PartnerAuth(scopes=[Scope.MATCHES_WRITE]).authenticate(_request(), token)


def test_a_client_credentials_token_gets_no_linking_only_scope() -> None:
    application = linking_application(scope_set=ScopeSet.READ_ONLY)
    token = _token(application, "profile:read", user=None)

    with pytest.raises(InsufficientScope):
        PartnerAuth(scopes=[Scope.PROFILE_READ]).authenticate(_request(), token)
