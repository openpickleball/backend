"""The overview showed totals of the requests without a word about the sign-in
area, which they leave out (#808, OD32). Made-up data only."""

import re
from html import unescape

import pytest
from django.test import Client
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.operations.request_health import CHARTS
from apps.operations.tests.dashboard_privacy import page_url
from config import counters
from config.tests.counter_store import CounterStore


@pytest.mark.parametrize("failed", [0, 50])
@pytest.mark.django_db
def test_od32_the_overview_says_that_sign_in_is_left_out(
    client: Client, counter_store: CounterStore, failed: int
) -> None:
    key = counters.window_key("web", timezone.now().timestamp())
    counter_store.hashes[key] = {
        "looks": "100",
        "result:app:2xx": "100",
        "result:app:5xx": str(failed),
    }
    client.force_login(UserFactory.create(is_staff=True, mfa=True))

    html = unescape(client.get(page_url()).content.decode())

    tile = html[html.index('id="tile-requests"') :].split("</div>")[0]
    text = " ".join(re.sub(r"<[^>]+>", " ", tile).split())
    assert f"{failed} of {100 + failed} requests outside sign-in" in text
    assert "Requests per minute by result, without sign-in" in html


@pytest.mark.parametrize(
    "chart_id", ["requests-per-minute", "error-rate", "rate-limited-by-area"]
)
def test_od32_a_chart_that_leaves_sign_in_out_says_so(chart_id: str) -> None:
    [chart] = [one for one in CHARTS if one.id == chart_id]

    assert chart.title.endswith(", without sign-in")
