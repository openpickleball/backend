"""The linked apps list survives a row deleted while it reads (issue #77).

The list reads the live tokens and codes, then the dates, in separate
queries. A removal in another tab, a moderator's withdrawal, or Account
deletion can delete an app's only row in between. That app is then no
longer linked and is left out, with no error. Made-up data only.
"""

import secrets
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from oauth2_provider.models import get_access_token_model

from apps.partners import linked_apps
from apps.partners.tests.factories import linking_application
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()


def test_an_app_whose_only_token_goes_between_reads_is_left_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = linking_application()
    account = PlayerFactory.create().account
    AccessToken.objects.create(
        application=application,
        user=account,
        token="",
        token_checksum=secrets.token_hex(32),
        expires=timezone.now() + timedelta(hours=1),
        scope="profile:read",
    )
    read_links = linked_apps.player_link_dates

    def delete_then_read(player_id: Any) -> Any:
        # Another request ends the token after the live tokens were read.
        AccessToken.objects.filter(user_id=account.pk).delete()
        return read_links(player_id)

    monkeypatch.setattr(linked_apps, "player_link_dates", delete_then_read)

    assert linked_apps.linked_apps(account) == []
