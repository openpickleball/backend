"""An application ends only its own tokens at ``/oauth/revoke_token/`` (#978).

Made-up data only.
"""

from collections.abc import Callable
from typing import Any

import pytest
from django.test import Client

from apps.partners.models import PartnerApplication
from apps.partners.tests.assistant_flow import (
    REVOKE_URL,
    live_tokens,
    post,
    stored_tokens,
)
from apps.partners.tests.factories import assistant_application, linking_application
from apps.partners.tests.linking_flow import basic_auth

pytestmark = pytest.mark.django_db


def _with_secret(application: PartnerApplication, token: str) -> Any:
    return Client().post(
        REVOKE_URL,
        {"token": token},
        headers={"Authorization": basic_auth(application.client_id)},
    )


def _as_assistant(application: PartnerApplication, token: str) -> Any:
    return post(application, REVOKE_URL, token=token)


@pytest.mark.parametrize(
    ("make", "revoke"),
    [(linking_application, _with_secret), (assistant_application, _as_assistant)],
    ids=["partner", "assistant"],
)
def test_an_application_cannot_end_another_applications_tokens(
    make: Callable[[], PartnerApplication],
    revoke: Callable[[PartnerApplication, str], Any],
) -> None:
    owner, other = make(), make()
    access, refresh = stored_tokens(owner)
    before = live_tokens(owner)
    assert before > 0

    answers = [revoke(other, token) for token in (access, refresh, "made-up")]

    # The same answer as for a token that does not exist.
    assert {(answer.status_code, answer.content) for answer in answers} == {(200, b"")}
    assert live_tokens(owner) == before
    # The application itself can end them.
    assert revoke(owner, refresh).status_code == 200
    assert live_tokens(owner) == 0
