"""The sandbox activity record and ``manage.py sandbox_check`` (#74).

In a sandbox deployment the activity middleware records, per application,
the partner API's 409 ``duplicate_match`` and 429 answers and whether the
next request waited for ``Retry-After``, in the cache, with no personal
data. ``sandbox_check`` reads that record and the database and prints an
advisory report. Both refuse to run outside a sandbox.
"""

import base64
from collections.abc import Iterator
from datetime import timedelta
from io import StringIO
from typing import Any

import pytest
from django.conf import settings
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import Client, override_settings
from django.utils import timezone
from oauth2_provider.models import get_access_token_model

from apps.events.models import Event
from apps.partners.models import PartnerApplication
from apps.sandbox import activity, seed

pytestmark = [pytest.mark.django_db, pytest.mark.match_age_limit]

AccessToken = get_access_token_model()
MIDDLEWARE = "apps.sandbox.middleware.SandboxActivityMiddleware"
LIST_URL = "/api/v1/partner/matches"
SCOPES = "matches:read matches:write ratings:read"


@pytest.fixture(autouse=True)
def _empty_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def sandbox() -> Iterator[None]:
    with override_settings(
        OPEN_SANDBOX=True, DEBUG=True, MIDDLEWARE=[*settings.MIDDLEWARE, MIDDLEWARE]
    ):
        call_command("sandbox_setup", stdout=StringIO())
        yield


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


def _submission(external_id: str) -> dict[str, Any]:
    application = PartnerApplication.objects.get(client_id=seed.SANDBOX_CLIENT_ID)
    event = Event.objects.get(organizer=application.organizer)
    return {
        "format": "singles",
        "event": event.public_code,
        "played_on": (timezone.localdate() - timedelta(days=1)).isoformat(),
        "best_of": 1,
        "game_target": 11,
        "scoring_type": "side_out",
        "external_id": external_id,
        "team_a": [{"platform_player_id": "sandbox-player-1"}],
        "team_b": [{"platform_player_id": "sandbox-player-8"}],
        "games": [{"team_a": 11, "team_b": 5}],
    }


def _submit(token: str, external_id: str = "partner-match-1") -> Any:
    return Client().post(
        LIST_URL,
        _submission(external_id),
        content_type="application/json",
        headers={"Authorization": f"Bearer {token}"},
    )


def _get(token: str) -> Any:
    return Client().get(LIST_URL, headers={"Authorization": f"Bearer {token}"})


def _check(*args: str) -> str:
    out = StringIO()
    call_command("sandbox_check", *args, stdout=out)
    return out.getvalue()


def _line(report: str, start: str) -> str:
    return next(line for line in report.splitlines() if start in line)


# The activity record.


def test_a_duplicate_submission_is_recorded(sandbox: None) -> None:
    token = _token()
    assert _submit(token).status_code == 201

    response = _submit(token)

    assert response.status_code == 409
    assert response.json()["code"] == "duplicate_match"
    assert activity.read(seed.SANDBOX_CLIENT_ID).duplicates == 1


def test_a_429_and_an_early_request_are_recorded(sandbox: None) -> None:
    token = _token()
    with override_settings(API_PARTNER_THROTTLE_PER_MINUTE=1):
        assert _get(token).status_code == 200
        throttled = _get(token)
        assert throttled.status_code == 429
        assert int(throttled["Retry-After"]) > 0
        assert _get(token).status_code == 429

    record = activity.read(seed.SANDBOX_CLIENT_ID)
    assert record.throttled == 2
    assert record.early == 1
    assert record.waited == 0
    assert record.retry_at is not None


def test_a_request_after_retry_after_counts_as_waiting(sandbox: None) -> None:
    token = _token()
    with override_settings(API_PARTNER_THROTTLE_PER_MINUTE=1):
        _get(token)
        assert _get(token).status_code == 429
    # As if Retry-After had passed.
    activity.write(
        seed.SANDBOX_CLIENT_ID,
        activity.read(seed.SANDBOX_CLIENT_ID).with_retry_at(
            timezone.now() - timedelta(seconds=1)
        ),
    )

    _get(token)

    record = activity.read(seed.SANDBOX_CLIENT_ID)
    assert record.waited == 1
    assert record.early == 0
    assert record.retry_at is None


def test_the_record_holds_counts_flags_and_times_only(sandbox: None) -> None:
    token = _token()
    with override_settings(API_PARTNER_THROTTLE_PER_MINUTE=1):
        _get(token)
        _get(token)

    stored = cache.get(activity.cache_key(seed.SANDBOX_CLIENT_ID))

    assert set(stored) == {
        "duplicates",
        "throttled",
        "early",
        "waited",
        "retry_at",
        "first_expiry",
        "refreshed",
    }
    assert all(
        isinstance(value, (int, float)) or value is None for value in stored.values()
    )


def test_a_request_without_a_partner_token_records_nothing(sandbox: None) -> None:
    assert _get("not-a-token").status_code == 401

    assert cache.get(activity.cache_key(seed.SANDBOX_CLIENT_ID)) is None


# The report.


def test_a_fresh_sandbox_reports_not_yet_everywhere(sandbox: None) -> None:
    report = _check("--client-id", seed.SANDBOX_CLIENT_ID)

    assert report.count("[not yet]") == 4
    assert "[pass]" not in report
    assert "advisory" in report
    assert "proves nothing" in report


def test_a_full_integration_passes_every_line(sandbox: None) -> None:
    token = _token()
    assert _submit(token).status_code == 201
    assert _submit(token).status_code == 409
    # The two submissions spent this minute's budget of 1.
    with override_settings(API_PARTNER_THROTTLE_PER_MINUTE=1):
        assert _get(token).status_code == 429
    activity.write(
        seed.SANDBOX_CLIENT_ID,
        activity.read(seed.SANDBOX_CLIENT_ID).with_retry_at(
            timezone.now() - timedelta(seconds=1)
        ),
    )
    _get(token)
    # The first token expired, and the application asked for a new one.
    AccessToken.objects.update(expires=timezone.now() - timedelta(seconds=1))
    _token()

    report = _check("--client-id", seed.SANDBOX_CLIENT_ID)

    assert report.count("[pass]") == 4, report
    assert "[not yet]" not in report
    assert "advisory" in report


def test_a_429_followed_by_an_early_request_is_not_a_pass(sandbox: None) -> None:
    token = _token()
    with override_settings(API_PARTNER_THROTTLE_PER_MINUTE=1):
        _get(token)
        _get(token)
        _get(token)

    report = _check("--client-id", seed.SANDBOX_CLIENT_ID)

    assert "[not yet]" in _line(report, "429")
    assert "before Retry-After" in _line(report, "429")


def test_seeded_matches_do_not_count_as_submitted(sandbox: None) -> None:
    report = _check("--client-id", seed.SANDBOX_CLIENT_ID)

    assert "[not yet]" in _line(report, "Submitted")


def test_an_unknown_client_id_is_refused(sandbox: None) -> None:
    with pytest.raises(CommandError, match="No application"):
        _check("--client-id", "made-up-unknown-client")


@override_settings(OPEN_SANDBOX=False, DEBUG=True)
def test_refuses_outside_a_sandbox() -> None:
    with pytest.raises(CommandError, match="OPEN_SANDBOX"):
        _check("--client-id", seed.SANDBOX_CLIENT_ID)


@override_settings(OPEN_SANDBOX=True, DEBUG=False)
def test_refuses_with_debug_off() -> None:
    with pytest.raises(CommandError, match="DJANGO_DEBUG"):
        _check("--client-id", seed.SANDBOX_CLIENT_ID)
