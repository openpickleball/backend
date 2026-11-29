"""A well-known file saved with a UTF-8 byte order mark passes (#373 review).

Some editors write a BOM at the start of a text file, which put three
bytes in front of the value on the first line. Made-up data only.
"""

from apps.clubs.models import CheckState
from apps.clubs.tests.network import FakeNetwork, page
from apps.clubs.verification_checks import check_domain

TOKEN = "made-up-token-0123456789abcdefghijklmnopqrstu"
FILE = "https://example.com/.well-known/open-verification.txt"


def test_a_leading_bom_is_ignored(verification_network: FakeNetwork) -> None:
    verification_network.pages[FILE] = page(
        body=b"\xef\xbb\xbf" + f"open-verification={TOKEN}\r\n".encode()
    )

    assert check_domain("https://example.com/", TOKEN) == CheckState.PASSED


def test_a_bom_inside_the_file_is_not_ignored(
    verification_network: FakeNetwork,
) -> None:
    verification_network.pages[FILE] = page(
        body=b"first\n\xef\xbb\xbf" + f"open-verification={TOKEN}".encode()
    )

    assert check_domain("https://example.com/", TOKEN) == CheckState.FAILED
