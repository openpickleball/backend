"""How many values fit in a GET of the partner rating lookup (#72 review).

gunicorn answers a request line over ``REQUEST_LINE_MAX`` with 414 before
Django runs (config/tests/test_gunicorn_request_line.py sends it to the
real server). These tests pin the figures ``lookup_partner_ratings``
documents. Made-up values only.
"""

from apps.matches.partner_reads import REQUEST_LINE_MAX
from apps.public_ids.codes import CodeType, generate
from apps.ratings.api import lookup_partner_ratings
from apps.ratings.schemas import PARTNER_RATINGS_GET_ID_LENGTH, PARTNER_RATINGS_MAX

PATH = "/api/v1/partner/ratings"


def _request_line(values: list[str]) -> str:
    return f"GET {PATH}?{'&'.join(values)} HTTP/1.1"


def _platform_ids(id_length: int) -> list[str]:
    organizer = f"organizer={generate(CodeType.ORGANIZER)}"
    ids = [
        f"platform_player_id={f'{index:03d}'.ljust(id_length, 'x')}"
        for index in range(PARTNER_RATINGS_MAX)
    ]
    return [organizer, *ids]


def test_the_documented_platform_id_length_fills_the_request_line() -> None:
    full = len(_request_line(_platform_ids(PARTNER_RATINGS_GET_ID_LENGTH)))
    longer = len(_request_line(_platform_ids(PARTNER_RATINGS_GET_ID_LENGTH + 1)))

    assert full <= REQUEST_LINE_MAX < longer


def test_a_full_batch_of_open_codes_fits() -> None:
    codes = [f"player={generate(CodeType.PLAYER)}" for _ in range(PARTNER_RATINGS_MAX)]

    assert len(_request_line(codes)) <= REQUEST_LINE_MAX


def test_the_description_gives_the_figures() -> None:
    description = " ".join((lookup_partner_ratings.__doc__ or "").split())

    assert f"{REQUEST_LINE_MAX} bytes" in description
    assert f"{PARTNER_RATINGS_MAX} OPEN Codes" in description
    assert (
        f"{PARTNER_RATINGS_MAX} platform player IDs of up to "
        f"{PARTNER_RATINGS_GET_ID_LENGTH} characters"
    ) in description
