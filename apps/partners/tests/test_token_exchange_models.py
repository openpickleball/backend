"""The stored MCP server secret and assistant API token (issue #945, ADR
0189). The database itself refuses an API token longer than 60 seconds and a
second current secret. Made-up data only.
"""

from datetime import timedelta
from typing import Any

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.partners.models import AssistantApiToken, McpServerSecret
from apps.partners.tests.exchange_flow import player_token

pytestmark = pytest.mark.django_db


def _secret(**values: Any) -> McpServerSecret:
    return McpServerSecret.objects.create(**{"secret_hash": "a" * 64, **values})


def _api_token(seconds: float) -> AssistantApiToken:
    now = timezone.now()
    return AssistantApiToken.objects.create(
        token_hash="b" * 64,
        player_token=player_token()[1],
        server_secret=_secret(),
        created_at=now,
        expires_at=now + timedelta(seconds=seconds),
    )


def test_a_row_of_60_seconds_is_stored() -> None:
    assert _api_token(60).pk


def test_a_longer_row_is_refused_by_the_database() -> None:
    with (
        pytest.raises(IntegrityError, match="partners_assistantapitoken_60_seconds"),
        transaction.atomic(),
    ):
        _api_token(61)


def test_a_later_change_cannot_make_a_row_longer() -> None:
    row = _api_token(60)

    with pytest.raises(IntegrityError), transaction.atomic():
        AssistantApiToken.objects.filter(pk=row.pk).update(
            expires_at=row.expires_at + timedelta(seconds=1)
        )


def test_only_one_secret_is_current() -> None:
    _secret()

    with pytest.raises(IntegrityError), transaction.atomic():
        _secret(secret_hash="c" * 64)
    assert _secret(secret_hash="c" * 64, ends_at=timezone.now()).pk


def test_ending_the_players_token_deletes_its_api_tokens() -> None:
    row = _api_token(60)

    row.player_token.delete()

    assert not AssistantApiToken.objects.exists()


def test_no_text_shows_a_hash() -> None:
    row = _api_token(60)

    assert str(row) == f"Assistant API token {row.pk}"
    assert str(row.server_secret) == f"MCP server secret {row.server_secret.pk}"
