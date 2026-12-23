"""A path's secret is filtered whatever stands before it (issue #717).

A rating card's token and a Log in with OPEN consent handle still got into
the request log and Sentry when something came between the prefix and the
secret, such as a second slash or an encoded space, or when the prefix was
spelled another way. Anyone can send such a path with a live secret in it.
Made-up values only.
"""

import pytest
from django.test import Client

from apps.embed.cards import card_token
from config.sentry import scrub_text

CARD = "/embed/v2/cards/"
CONSENT = "/api/v1/me/link-requests/"
HANDLE = "made-up-consent-handle-Zq8vK2"

# What comes right after the prefix, before the secret, as a request sends it.
BEFORE = ["", "/", "x/", "x/y/", "%20", "%09", "%0A", "%0D%0A", "%22", "%3F", "%23"]


def _secret(prefix: str) -> tuple[str, list[str]]:
    """A live secret for ``prefix``, and the parts no line may hold."""
    if "link-requests" in prefix.lower():
        return HANDLE, [HANDLE]
    token = card_token("made-up-client", "P-AAAA-AAAA")
    payload, _, signature = token.split(":")
    return token, [payload, signature]


def _logged(capsys: pytest.CaptureFixture[str], path: str) -> str:
    capsys.readouterr()
    # Refused or not found: either is logged with its path.
    assert Client().post(path).status_code >= 400
    out = capsys.readouterr().out
    assert out
    return out


@pytest.mark.parametrize("before", BEFORE)
@pytest.mark.parametrize("prefix", [CARD, CONSENT])
def test_the_request_log_has_no_secret(
    capsys: pytest.CaptureFixture[str], prefix: str, before: str
) -> None:
    secret, parts = _secret(prefix)

    out = _logged(capsys, f"{prefix}{before}{secret}")

    assert prefix in out
    assert [part for part in parts if part in out] == []


@pytest.mark.parametrize(
    "prefix",
    [
        "/embed//v2/cards/",
        "/embed/v2//cards//",
        "/EMBED/v2/cards/",
        "/embed/V2/Cards/",
        "/api/v1/me//link-requests/",
        "/api/v1/ME/Link-Requests/",
    ],
)
def test_another_spelling_of_the_prefix_is_filtered_too(
    capsys: pytest.CaptureFixture[str], prefix: str
) -> None:
    secret, parts = _secret(prefix)

    out = _logged(capsys, f"{prefix}{secret}")
    scrubbed = scrub_text(f"Not Found: {prefix}{secret}")

    assert [part for part in parts if part in out + scrubbed] == []


@pytest.mark.parametrize(
    "before", ["", "/", "x/", "x/y/", " ", "\t", "\n", "\r\n", '"', "?", "#"]
)
@pytest.mark.parametrize("prefix", [CARD, CONSENT])
def test_scrubbed_text_has_no_secret(prefix: str, before: str) -> None:
    secret, parts = _secret(prefix)

    text = scrub_text(f"Not Found: {prefix}{before}{secret}")

    assert text.startswith(f"Not Found: {prefix}")
    assert [part for part in parts if part in text] == []
