"""A query with a percent escape that is not two hex digits (issue #943).

oauthlib refuses to read one, and its ``ValueError`` was a 500 at every
endpoint under ``/oauth/``, for anybody. Made-up data only.
"""

from typing import Any

import pytest
from django.test import Client

from apps.partners.models import LinkRequest
from apps.partners.scopes import ASSISTANT_RESOURCE as RESOURCE
from apps.partners.tests.assistant_flow import REVOKE_URL, SCOPE, post, stored_tokens
from apps.partners.tests.factories import assistant_application, linking_application
from apps.partners.tests.linking_flow import (
    TOKEN_URL,
    authorize_url,
    consent_handle,
    signed_in,
)
from apps.partners.views import DEVICE_CODE_GRANT, REFUSED_PAGE
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

MALFORMED = ["%zz", "a=%zz", "a=%G0", "a=%2&b=1", "a=%%41", "a=%u0041"]
# oauthlib reads these: an escape cut off at the very end, and any character
# that Django escapes.
READ = ["a=%", "a=%2", "a=%00", "a=%ff", "a=%C3%A9", 'a="<>[]{}|^`', "a=#", "a=\xe9"]


def _browser() -> Client:
    browser = signed_in(PlayerFactory.create().account)
    browser.raise_request_exception = False
    return browser


def _query(assistant: bool) -> tuple[str, str]:
    """The path and the query of a good authorize request."""
    url = (
        authorize_url(assistant_application(), scope=SCOPE)
        if assistant
        else authorize_url(linking_application())
    )
    path, query = url.split("?", 1)
    return path, query


@pytest.mark.parametrize("malformed", MALFORMED)
@pytest.mark.parametrize("assistant", [True, False])
def test_authorize_answers_a_malformed_query_with_the_fixed_page(
    assistant: bool, malformed: str, settings: Any
) -> None:
    path, query = _query(assistant)
    browser = _browser()

    for sent in (f"{query}&{malformed}", f"{malformed}&{query}"):
        answer = browser.get(path, QUERY_STRING=sent)
        assert answer.status_code == 400
        assert answer.content.decode() == REFUSED_PAGE
        assert answer["Cache-Control"] == "no-store"
        assert "Location" not in answer.headers
    assert not LinkRequest.objects.exists()

    # Both counted against the address's limit.
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 2
    assert browser.get(path, QUERY_STRING=query).status_code == 429


@pytest.mark.parametrize("read", READ)
@pytest.mark.parametrize("assistant", [True, False])
def test_authorize_still_takes_what_it_can_read(assistant: bool, read: str) -> None:
    path, query = _query(assistant)

    answer = _browser().get(path, QUERY_STRING=f"{query}&{read}")

    assert consent_handle(answer)


@pytest.mark.parametrize("malformed", MALFORMED)
@pytest.mark.parametrize("url", [TOKEN_URL, REVOKE_URL])
def test_the_token_endpoints_answer_as_for_any_other_query(
    url: str, malformed: str, settings: Any, counter_store: Any
) -> None:
    application = assistant_application()
    _, raw = stored_tokens(application)
    form = {"grant_type": "refresh_token", "refresh_token": raw, "token": raw}
    client = Client(raise_request_exception=False)
    data = {"client_id": application.client_id, **form}
    usual = client.post(f"{url}?a=b", data)
    assert usual.status_code == 400

    answer = client.post(url, data, QUERY_STRING=malformed)

    assert answer.status_code == 400, answer.content
    assert answer.json() == usual.json()
    assert answer.json()["error"] == "invalid_request"
    assert answer["Content-Type"] == usual["Content-Type"]
    assert answer["Cache-Control"] == "no-store"
    assert counter_store.refusals() == {"partner_tokens:invalid_request": 2}
    # The address is counted for both, and the token still works.
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 2
    assert client.post(url, {"client_id": "x"}).status_code == 429
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 30
    assert post(application, url, resource=RESOURCE, **form).status_code == 200


@pytest.mark.parametrize("grant", ["client_credentials", DEVICE_CODE_GRANT])
def test_every_grant_gets_the_same_answer(grant: str) -> None:
    answer = Client(raise_request_exception=False).post(
        TOKEN_URL, {"grant_type": grant}, QUERY_STRING="%zz"
    )

    assert answer.status_code == 400, answer.content
    assert answer.json()["error"] == "invalid_request"


@pytest.mark.parametrize("url", [TOKEN_URL, REVOKE_URL])
def test_another_method_still_gets_405(url: str) -> None:
    assert Client().get(url, QUERY_STRING="%zz").status_code == 405
