"""A token request whose connection ends while it runs gets no token (issue
#944, ADR 0191).

The connection is checked when the code or the refresh token is, and its
time left is read again when the token is saved. With less than a second
left, a token would be dead on arrival. Made-up data only.
"""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.partners import assistant_connections
from apps.partners.models import AssistantConnection
from apps.partners.tests.assistant_flow import (
    AccessToken,
    Grant,
    RefreshToken,
    exchange,
    refresh,
    stored_code,
    stored_tokens,
)
from apps.partners.tests.factories import assistant_application

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("left", [timedelta(0), timedelta(milliseconds=900)])
@pytest.mark.parametrize("grant", ["code", "refresh"])
def test_a_connection_that_ends_before_the_save_gets_no_token(
    monkeypatch: pytest.MonkeyPatch, grant: str, left: timedelta
) -> None:
    application = assistant_application()
    if grant == "code":
        code = stored_code(application)
    else:
        _, raw = stored_tokens(application)
    held = [model.objects.count() for model in (AccessToken, RefreshToken, Grant)]
    connections = AssistantConnection.objects.count()
    counted: list[str] = []

    def count(bucket: str) -> bool:
        counted.append(bucket)
        return True

    monkeypatch.setattr("apps.partners.oauth.assistant_throttle.allow_bucket", count)
    # Only the save asks for the seconds left.
    now = timezone.now()
    monkeypatch.setattr(assistant_connections, "ends_at", lambda allowed_at: now + left)
    monkeypatch.setattr(timezone, "now", lambda: now)

    response = (
        exchange(application, *code) if grant == "code" else refresh(application, raw)
    )

    assert response.status_code == 400, response.content
    assert response.json()["error"] == "invalid_grant"
    assert response["Content-Type"] == "application/json"
    assert response["Cache-Control"] == "no-store"
    assert counted == []
    assert AssistantConnection.objects.count() == connections
    assert [
        model.objects.count() for model in (AccessToken, RefreshToken, Grant)
    ] == held
    assert not RefreshToken.objects.filter(revoked__isnull=False).exists()
