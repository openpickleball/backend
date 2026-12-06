"""``stored_website_host`` is a pure parse of the stored URL (#470)."""

import pytest

from apps.clubs.website_host import stored_website_host


@pytest.mark.parametrize(
    ("website", "host"),
    [
        ("https://example.com", "example.com"),
        ("https://Example.COM./made-up-ladder?page=1", "example.com"),
        ("HTTPS://club.example.org:8443/events", "club.example.org"),
        ("https://user@example.net/", "example.net"),
        ("", None),
        ("http://example.com/", None),
        ("ftp://example.com/", None),
        ("example.com", None),
        ("https:///made-up-path", None),
        ("https://192.0.2.10/", None),
        ("https://[2001:db8::1]/", None),
        ("https://[2001:db8::1/", None),
    ],
)
def test_the_host_of_the_stored_website(website: str, host: str | None) -> None:
    assert stored_website_host(website) == host
