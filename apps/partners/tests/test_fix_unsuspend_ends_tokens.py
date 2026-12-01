"""Unsuspending ends the tokens issued while suspended (issue #29).

A token request that loaded the application as approved before a
suspension committed can insert its token after the suspension ended
every token. Unsuspending must end it too, so it never works again.
Tokens are made up.
"""

import secrets
from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.partners.approval import (
    approve_application,
    suspend_application,
    unsuspend_application,
)
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import reviewable_application, reviewer

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("apps.partners.tests.test_auth"),
]

AccessToken = get_access_token_model()
REASON = "Made-up review reason."
READ = "/partner-test/ratings-read"


def test_a_token_made_while_suspended_fails_after_unsuspend() -> None:
    application = reviewable_application(organizer=verified_organizer())
    approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )
    suspend_application(application, actor=reviewer(), reason=REASON)
    raw = secrets.token_urlsafe(32)
    racing = AccessToken(
        application=application,
        scope="ratings:read",
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(racing, raw)
    racing.save()

    unsuspend_application(application, actor=reviewer(), reason=REASON)

    assert not AccessToken.objects.filter(pk=racing.pk).exists()
    response = Client().get(READ, headers={"Authorization": f"Bearer {raw}"})
    assert response.status_code == 401
    event = AuditEvent.objects.get(action=AuditAction.OAUTH_APP_UNSUSPEND)
    assert event.after is not None
    assert event.after["credentials_ended"] == 1
