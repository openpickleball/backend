"""The verification request notice gives the exact deadline (#394).

The time to answer ends at the question's time plus the days, to the
minute, and the daily task closes the request on its first run after
that. A date alone reads as the whole day, so the notice shows the date
and time in UTC, as the invite emails do. Made-up data only.
"""

from datetime import UTC, datetime

import pytest

from apps.clubs.emails import NOTICE_CLOSED, NOTICE_QUESTION, render_verification_notice

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("kind", [NOTICE_QUESTION, NOTICE_CLOSED])
def test_a_question_asked_at_one_shows_the_exact_time(kind: str) -> None:
    message = render_verification_notice(
        "made.up.admin@example.com",
        kind=kind,
        organizer_code="G-MADE-UP1",
        answer_by=datetime(2026, 12, 13, 1, 0, tzinfo=UTC),
    )

    body = str(message.body)
    html = str(message.alternatives[0][0])
    assert "2026-12-13 01:00 UTC" in body
    assert "2026-12-13 01:00 UTC" in html
    assert "(UTC)" not in body
