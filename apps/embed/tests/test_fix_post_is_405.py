"""A POST to the card from a real client is a 405, not a CSRF refusal (#96).

The default test client skips the CSRF check, so it hid the 403 that
``CsrfViewMiddleware`` gave before the view's own 405.
"""

import pytest
from django.test import Client


@pytest.mark.parametrize("path", ["/embed/v1/players/zzz/card", "/embed/v2/cards/zzz"])
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_another_method_is_405_with_the_csrf_check_on(method: str, path: str) -> None:
    client = Client(enforce_csrf_checks=True)

    response = client.generic(method, path)

    assert response.status_code == 405
    assert response["Allow"] == "GET, HEAD"
    assert response["X-Frame-Options"] == "DENY"
