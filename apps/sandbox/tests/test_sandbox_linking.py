"""Log in with OPEN in the local partner sandbox (#597).

The seeded application is approved for Log in with OPEN with one https
redirect URI, and every seeded player signs in with the published
sandbox password, so a partner can try account linking end to end
against the sandbox. The flow below uses the real headless login, the
authorize step, the consent API, and the token endpoint: no test
shortcut on the player's side. Made-up data only.
"""

from collections.abc import Iterator
from io import StringIO

import pytest
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, override_settings

from apps.accounts.agreements import agreements_pending
from apps.partners.approval import linking_problem
from apps.partners.models import PartnerApplication
from apps.partners.scopes import linking_scopes_for
from apps.platform_links.models import PlatformPlayerLink
from apps.sandbox import seed
from apps.sandbox.tests.linking import (
    LINKING_SCOPES,
    SANDBOX,
    STATE,
    authorize,
    base,
    consent,
    exchange,
    pkce,
    query,
    sign_in,
)

pytestmark = [pytest.mark.django_db, pytest.mark.match_age_limit]


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # allauth's login limits and the partner throttle live in the cache.
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def seeded() -> Iterator[str]:
    with override_settings(**SANDBOX):
        out = StringIO()
        call_command("sandbox_setup", stdout=out)
        yield out.getvalue()


def _application() -> PartnerApplication:
    return PartnerApplication.objects.get(client_id=seed.SANDBOX_CLIENT_ID)


# Criterion 1: the application.


def test_the_application_is_approved_for_log_in_with_open(seeded: str) -> None:
    application = _application()

    assert application.is_sandbox is True
    assert application.client_type == PartnerApplication.CLIENT_CONFIDENTIAL
    assert application.redirect_uris == "https://localhost:8443/callback"
    assert seed.SANDBOX_REDIRECT_URI == "https://localhost:8443/callback"
    assert application.linking_approved_at is not None
    assert application.linking_approved_by_id is not None
    assert application.linking_first_approved_at is None
    assert application.linking_first_approved_by_id is None
    assert linking_problem(application) is None
    assert sorted(scope.value for scope in linking_scopes_for(application)) == (
        LINKING_SCOPES
    )


def test_the_linking_approval_is_inert_outside_a_sandbox(seeded: str) -> None:
    application = _application()

    with override_settings(OPEN_SANDBOX=False):
        assert linking_scopes_for(application) == frozenset()


# Criterion 2: the player Accounts.


def test_every_player_signs_in_with_the_published_password(seeded: str) -> None:
    accounts = get_user_model().objects
    for spec in seed.SANDBOX_PLAYERS:
        account = accounts.get_by_natural_key(spec.email)
        assert spec.email == f"{spec.platform_player_id}@sandbox.invalid"
        assert account.check_password(seed.SANDBOX_PLAYER_PASSWORD)
        assert EmailAddress.objects.filter(
            user=account, email=spec.email, verified=True, primary=True
        ).exists()
        assert not Authenticator.objects.filter(user=account).exists()
    player_emails = [spec.email for spec in seed.SANDBOX_PLAYERS]
    assert (
        not accounts.filter(email__in=player_emails)
        .filter(agreements_pending())
        .exists()
    )


def test_the_owner_and_moderator_keep_unusable_passwords(seeded: str) -> None:
    accounts = get_user_model().objects

    for email in (seed.OWNER_EMAIL, seed.MODERATOR_EMAIL):
        assert not accounts.get_by_natural_key(email).has_usable_password()


# Criterion 3: the flow end to end.


def _code(platform_player_id: str) -> str:
    return (
        PlatformPlayerLink.objects.select_related("player")
        .get(platform_player_id=platform_player_id)
        .player.public_code
    )


@pytest.mark.parametrize("platform_player_id", ["sandbox-player-1", "sandbox-player-9"])
def test_a_seeded_player_links_end_to_end(seeded: str, platform_player_id: str) -> None:
    with override_settings(**SANDBOX):
        client, signed_in = sign_in(f"{platform_player_id}@sandbox.invalid")
        assert signed_in.status_code == 200, signed_in.content
        verifier, challenge = pkce()

        approved = consent(client, "approve", authorize(client, challenge))

        assert approved.status_code == 200, approved.content
        redirect_to = approved.json()["redirect_to"]
        assert base(redirect_to) == seed.SANDBOX_REDIRECT_URI
        assert query(redirect_to)["state"] == [STATE]
        issued = exchange(query(redirect_to)["code"][0], verifier)
        assert issued.status_code == 200, issued.content
        assert sorted(issued.json()["scope"].split()) == LINKING_SCOPES
        player = Client(
            headers={"Authorization": f"Bearer {issued.json()['access_token']}"}
        )

        me = player.get("/api/v1/me")
        eligibility = player.get("/api/v1/me/eligibility")
        linked = player.put(
            "/api/v1/me/platform-link",
            {"platform_player_id": "made-up-partner-player-1"},
            content_type="application/json",
        )

        assert me.status_code == 200, me.content
        assert me.json()["player"] == _code(platform_player_id)
        assert eligibility.status_code == 200, eligibility.content
        assert linked.status_code == 201, linked.content


def test_the_token_endpoint_refuses_the_code_outside_a_sandbox(seeded: str) -> None:
    with override_settings(**SANDBOX):
        client, signed_in = sign_in("sandbox-player-3@sandbox.invalid")
        assert signed_in.status_code == 200, signed_in.content
        verifier, challenge = pkce()
        approved = consent(client, "approve", authorize(client, challenge))
        assert approved.status_code == 200, approved.content
        code = query(approved.json()["redirect_to"])["code"][0]

    with override_settings(OPEN_SANDBOX=False, DEBUG=True):
        refused = exchange(code, verifier)

    assert refused.status_code == 400, refused.content
    assert "access_token" not in refused.json()


def test_a_wrong_password_is_refused(seeded: str) -> None:
    with override_settings(**SANDBOX):
        _, response = sign_in(
            "sandbox-player-1@sandbox.invalid", "made-up-wrong-password"
        )

    assert response.status_code == 400, response.content


def test_deny_returns_access_denied_to_the_redirect_uri(seeded: str) -> None:
    with override_settings(**SANDBOX):
        client, signed_in = sign_in("sandbox-player-2@sandbox.invalid")
        assert signed_in.status_code == 200, signed_in.content

        denied = consent(client, "deny", authorize(client, pkce()[1]))

    assert denied.status_code == 200, denied.content
    redirect_to = denied.json()["redirect_to"]
    assert base(redirect_to) == seed.SANDBOX_REDIRECT_URI
    assert query(redirect_to)["error"] == ["access_denied"]


# Criterion 4: the output.


def test_the_output_names_how_to_log_in_with_open(seeded: str) -> None:
    lines = seeded.splitlines()

    assert "Authorize URL:  http://localhost:5173/oauth/authorize/" in lines
    assert "Redirect URI:   https://localhost:8443/callback" in lines
    assert f"Linking scopes: {' '.join(LINKING_SCOPES)}" in lines
    assert f"Player pass:    {seed.SANDBOX_PLAYER_PASSWORD}" in lines
    for spec in seed.SANDBOX_PLAYERS:
        line = next(line for line in lines if spec.platform_player_id + " " in line)
        assert spec.email in line
    assert "pbkdf2" not in seeded
    assert "argon2" not in seeded


def test_an_older_sandbox_says_log_in_with_open_is_not_set_up(seeded: str) -> None:
    """A sandbox seeded by an image before #597: no redirect URI, no
    linking approval, and players with unusable passwords."""
    PartnerApplication.objects.filter(client_id=seed.SANDBOX_CLIENT_ID).update(
        redirect_uris="", linking_approved_at=None, linking_approved_by=None
    )
    for spec in seed.SANDBOX_PLAYERS:
        account = get_user_model().objects.get_by_natural_key(spec.email)
        account.set_unusable_password()
        account.save(update_fields=["password"])

    with override_settings(**SANDBOX):
        out = StringIO()
        call_command("sandbox_setup", stdout=out)
    again = out.getvalue()

    assert (
        "Log in with OPEN: not set up in this sandbox. Reset it with a newer "
        'image (docs/partners/sandbox.md, "Reset").'
    ) in again.splitlines()
    for label in ("Authorize URL", "Redirect URI", "Linking scopes", "Player pass"):
        assert label not in again
    assert seed.SANDBOX_PLAYER_PASSWORD not in again
    assert "@sandbox.invalid" not in again
    assert "sign-in email" not in again
    # The other lines still print, each player with an OPEN Code.
    assert "client_secret:" in again
    for spec in seed.SANDBOX_PLAYERS:
        line = next(
            line for line in again.splitlines() if f"{spec.platform_player_id} " in line
        )
        assert f"{spec.first_name} {spec.last_name}" in line
