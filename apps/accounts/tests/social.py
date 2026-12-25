"""Helpers for social login tests (#176, ADR 0151).

The test settings install allauth's ``dummy`` provider, which stands in for
a real one: its authenticate form takes the provider's answer (an id, an
address, whether the provider verified it, a name) from the test.
Made-up data only.
"""

from typing import Any
from urllib.parse import parse_qs, urlsplit

from apps.accounts.tests.headless import BROWSER, HeadlessSession

# The web app's page a provider login returns to.
CALLBACK_URL = "/account/provider/callback"
# The dummy provider's made-up profile: a name that must never reach a
# Player, and an id the provider gives the person.
PROVIDER_FIRST_NAME = "Provideria"
PROVIDER_LAST_NAME = "Profilename"
PROVIDER_UID = 4242


def redirect_to_provider(
    session: HeadlessSession,
    *,
    process: str = "login",
    callback_url: str = CALLBACK_URL,
    provider: str = "dummy",
) -> Any:
    """POST allauth's redirect form, as the web app's form does."""
    assert session.base == BROWSER
    return session.client.post(
        f"{BROWSER}/auth/provider/redirect",
        {"provider": provider, "callback_url": callback_url, "process": process},
        headers=session._headers(),
    )


def provider_answers(
    session: HeadlessSession,
    location: str,
    *,
    uid: int = PROVIDER_UID,
    email: str = "",
    verified: bool = False,
    first_name: str = PROVIDER_FIRST_NAME,
    last_name: str = PROVIDER_LAST_NAME,
) -> Any:
    """The dummy provider's answer: post its form at ``location`` (the
    redirect's target, with the state), as the provider's callback would
    return."""
    data: dict[str, Any] = {
        "id": uid,
        "email": email,
        "first_name": first_name,
        "last_name": last_name,
    }
    if verified:
        data["email_verified"] = "on"
    return session.client.post(location, data, headers=session._headers())


def provider_login(
    session: HeadlessSession,
    *,
    process: str = "login",
    callback_url: str = CALLBACK_URL,
    **answer: Any,
) -> Any:
    """A whole provider round trip: the redirect form, then the provider's
    answer. Returns the callback's redirect back to the web app."""
    started = redirect_to_provider(session, process=process, callback_url=callback_url)
    assert started.status_code == 302, started
    return provider_answers(session, started["Location"], **answer)


def error_of(response: Any) -> str | None:
    """The ``error`` query parameter of a redirect, or None."""
    assert response.status_code == 302, response
    values = parse_qs(urlsplit(response["Location"]).query).get("error")
    return values[0] if values else None


def pending_flow(session: HeadlessSession) -> dict[str, Any] | None:
    """The session's pending flow, from ``auth/session``, or None."""
    data = session.get("auth/session").json().get("data", {})
    for flow in data.get("flows", []):
        if flow.get("is_pending"):
            pending: dict[str, Any] = flow
            return pending
    return None
