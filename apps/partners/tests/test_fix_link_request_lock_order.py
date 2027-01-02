"""A new Link Request holds the Account before it deletes the Account's
expired ones, in the order of every path that ends an app's access (issue
#944, ADR 0191).

Each of those paths holds the Account ``FOR UPDATE`` and then deletes the
same rows. Each side runs on its own connection. Made-up data only.
"""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.partners import linked_apps, linking
from apps.partners.linked_apps import revoke_linked_app
from apps.partners.models import LinkRequest
from apps.partners.scopes import ASSISTANT_RESOURCE
from apps.partners.tests.assistant_flow import SCOPE, live_tokens, stored_tokens
from apps.partners.tests.factories import LINKING_REDIRECT_URI, assistant_application
from apps.partners.tests.test_assistant_access_races import (
    Other,
    _change_password,
    _run_inside,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def _no_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A committed Audit Event could not be flushed after the test."""
    monkeypatch.setattr(linked_apps, "record_event", lambda **kwargs: None)


@pytest.mark.parametrize("ending", ["password change", "removal"])
def test_a_new_request_and_an_ending_never_deadlock(
    monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """The ending starts once the expired request's row is deleted."""
    account = UserFactory.create()
    application = assistant_application()
    stored_tokens(application, account=account)

    def ask() -> Any:
        return linking.create_link_request(
            account=account,
            application=application,
            redirect_uri=LINKING_REDIRECT_URI,
            scopes=[SCOPE],
            state="made-up",
            code_challenge="c" * 43,
            resource=ASSISTANT_RESOURCE,
        )

    ask()
    LinkRequest.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    end = Other(
        lambda: (
            _change_password(account)
            if ending == "password change"
            else revoke_linked_app(account, application.client_id)
        )
    )
    # ``hash_handle`` runs between the delete and the insert.
    _run_inside(monkeypatch, linking, "hash_handle", lambda: end.start(waits=True))

    assert ask()
    end.finish()

    assert live_tokens(application) == 0
    assert not LinkRequest.objects.exists()
