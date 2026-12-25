"""The seeded and own match counts after a partner correction (#74).

A Correction keeps the corrected match's external ID, so a correction of
a seeded match also starts with ``sandbox-seed-``. ``sandbox_setup`` still
prints the seeded count, and ``sandbox_check`` counts each own match once.
"""

import base64
from collections.abc import Iterator
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.test import Client, override_settings

from apps.matches.models import Match, MatchStatus
from apps.partners.models import PartnerApplication
from apps.sandbox import seed

pytestmark = [pytest.mark.django_db, pytest.mark.match_age_limit]

SCOPES = "matches:read matches:write"


@pytest.fixture
def sandbox() -> Iterator[None]:
    with override_settings(OPEN_SANDBOX=True, DEBUG=True):
        yield


def _run(command: str, *args: str) -> str:
    out = StringIO()
    call_command(command, *args, stdout=out)
    return out.getvalue()


def _token() -> str:
    pair = f"{seed.SANDBOX_CLIENT_ID}:{seed.SANDBOX_CLIENT_SECRET}".encode()
    response = Client().post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": SCOPES},
        headers={"Authorization": f"Basic {base64.b64encode(pair).decode()}"},
    )
    assert response.status_code == 200, response.content
    token: str = response.json()["access_token"]
    return token


def _correct(token: str, match: Match) -> Any:
    return Client().patch(
        f"/api/v1/partner/matches/{match.public_code}",
        {
            "played_on": match.played_on.isoformat(),
            "format": match.format,
            "games": [{"team_a": 11, "team_b": 1}],
        },
        content_type="application/json",
        headers={"Authorization": f"Bearer {token}"},
    )


def _confirmed_singles(external_id_prefix: str) -> Match:
    match = (
        Match.objects.filter(
            external_id__startswith=external_id_prefix,
            status=MatchStatus.CONFIRMED,
            format="singles",
        )
        .order_by("played_on")
        .first()
    )
    assert match is not None
    return match


def test_a_corrected_seeded_match_keeps_the_seeded_count(sandbox: None) -> None:
    first = _run("sandbox_setup")
    response = _correct(_token(), _confirmed_singles(seed.EXTERNAL_ID_PREFIX))
    assert response.status_code == 200, response.content

    again = _run("sandbox_setup")

    assert f"Seeded matches: {len(seed.SANDBOX_MATCHES)}" in first
    assert again.splitlines()[1:] == first.splitlines()[1:]


def test_a_corrected_own_match_counts_once(sandbox: None) -> None:
    _run("sandbox_setup")
    application = PartnerApplication.objects.get(client_id=seed.SANDBOX_CLIENT_ID)
    seeded = _confirmed_singles(seed.EXTERNAL_ID_PREFIX)
    token = _token()
    created = Client().post(
        "/api/v1/partner/matches",
        {
            "external_id": "partner-own-1",
            "event": seeded.event.public_code if seeded.event else "",
            "played_on": seeded.played_on.isoformat(),
            "format": "singles",
            "team_a": [{"platform_player_id": "sandbox-player-1"}],
            "team_b": [{"platform_player_id": "sandbox-player-2"}],
            "games": [{"team_a": 11, "team_b": 4}],
        },
        content_type="application/json",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert created.status_code == 201, created.content
    own = Match.objects.get(
        submitted_by_application=application, external_id="partner-own-1"
    )
    assert _correct(token, own).status_code == 200

    report = _run("sandbox_check", "--client-id", seed.SANDBOX_CLIENT_ID)

    assert "Submitted matches of its own: 1." in report
