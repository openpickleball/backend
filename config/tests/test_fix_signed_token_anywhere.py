"""A card token is filtered by its own shape, wherever it stands (issue #717).

The filter looked for the address a token belongs in. A mistyped address, or
one another rule had already changed, still wrote a live token to the request
log and to Sentry. Made-up values only.
"""

import time

import pytest
from django.test import Client

from apps.embed.cards import card_token
from config.sentry import scrub_text, without_path_tokens

HANDLE = "made-up-consent-handle-Zq8vK2"

# As a request sends them, then what the server reads.
CARD_PATHS = {
    "/embed/v2/cards%20/": "/embed/v2/cards /",
    "/embed/v2/cards;/": "/embed/v2/cards;/",
    "/embed/./v2/cards/": "/embed/./v2/cards/",
    "/embed/v1/cards/": "/embed/v1/cards/",
    "/embed/v2/card/": "/embed/v2/card/",
    "/embed/v2/cards/a@b.cc/": "/embed/v2/cards/a@b.cc/",
    "/nothing-here/": "/nothing-here/",
}
HANDLE_PATHS = {
    "/api/v1/me/link-requests%20/": "/api/v1/me/link-requests /",
    "/api/v1/me/link-requests;/": "/api/v1/me/link-requests;/",
    "/api/v1/me/link-requests/a@b.cc/": "/api/v1/me/link-requests/a@b.cc/",
}


def _parts(token: str) -> list[str]:
    payload, _, signature = token.split(":")
    return [payload, signature]


def _logged(capsys: pytest.CaptureFixture[str], path: str) -> str:
    capsys.readouterr()
    assert Client().post(path).status_code >= 400
    out = capsys.readouterr().out
    assert out
    return out


@pytest.mark.parametrize("path", CARD_PATHS)
def test_the_request_log_has_no_token(
    capsys: pytest.CaptureFixture[str], path: str
) -> None:
    token = card_token("made-up-client", "P-AAAA-AAAA")

    out = _logged(capsys, path + token)

    assert [part for part in _parts(token) if part in out] == []


@pytest.mark.parametrize("path", HANDLE_PATHS)
def test_the_request_log_has_no_consent_handle(
    capsys: pytest.CaptureFixture[str], path: str
) -> None:
    assert HANDLE not in _logged(capsys, path + HANDLE)


@pytest.mark.parametrize("colon", [":", "%3A", "%3a"])
@pytest.mark.parametrize("client_id", ["c", "made-up-client", "\u00e9" * 255])
@pytest.mark.parametrize(
    "before",
    [
        *CARD_PATHS.values(),
        # The raw request line, not decoded.
        *CARD_PATHS,
        "/embed/v2%2Fcards/",
        "/embed/v2/%63ards/",
        "",
        '"',
        "card=",
    ],
)
def test_scrubbed_text_has_no_token(before: str, client_id: str, colon: str) -> None:
    token = card_token(client_id, "P-AAAA-AAAA")

    text = scrub_text(f"Not Found: {before}{token.replace(':', colon)} HTTP/1.1")

    assert text.startswith("Not Found: ")
    assert [part for part in _parts(token) if part in text] == []


@pytest.mark.parametrize("before", [*HANDLE_PATHS.values(), *HANDLE_PATHS])
def test_scrubbed_text_has_no_consent_handle(before: str) -> None:
    assert HANDLE not in scrub_text(f"Not Found: {before}{HANDLE}/approve")


@pytest.mark.parametrize(
    ("text", "scrubbed"),
    [
        ("Not Found: /embed/v2/cards/abc", "Not Found: /embed/v2/cards/[Filtered]"),
        (
            "/api/v1/me/link-requests/abc/approve",
            "/api/v1/me/link-requests/[Filtered]",
        ),
    ],
)
def test_an_ordinary_address_reads_as_before(text: str, scrubbed: str) -> None:
    assert scrub_text(text) == scrubbed


@pytest.mark.parametrize(
    "text",
    [
        "Not Found: /embed/v2/cards",
        "Not Found: /api/v1/me/link-requests",
        "Not Found: /embed/v1/players/P-AAAA-AAAA/card",
        "took 12:30:45 from 2026-12-23T12:30:45.123+00:00",
        "Task apps.ratings.tasks.replay[a1b2c3d4-1111-4222-8333-444455556666] "
        "succeeded in 0.12s: None",
        "request a1b2c3d4111142228333444455556666:ok:done",
        "sandbox-player-1:2026:short",
    ],
)
def test_ordinary_text_is_untouched(text: str) -> None:
    assert scrub_text(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "a-" * 400_000,
        "a:" * 400_000,
        ("a" * 50 + ":abcdef:") * 10_000,
        "/embed//" * 100_000,
        "/me/" * 200_000,
    ],
    ids=["hyphens", "colons", "near tokens", "embed", "me"],
)
def test_long_text_is_filtered_quickly(text: str) -> None:
    # A pattern that starts again at every character takes minutes here.
    started = time.monotonic()

    without_path_tokens(text)

    assert time.monotonic() - started < 10
