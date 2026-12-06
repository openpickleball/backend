"""``refusals_unlogged`` leaves out only the refusal warning (#470).

Inside it a refused URL still raises; after it a refusal logs again;
and ``request`` always logs its refusal, even when a caller wraps it.
"""

import logging

import pytest

from apps.outbound_http import client
from apps.outbound_http.client import DestinationRefused

REFUSED = "https://192.0.2.10/made-up"


def _refusal_logs(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        record
        for record in caplog.records
        if "Outbound request refused" in record.getMessage()
    ]


def test_inside_it_a_refused_url_still_raises_and_logs_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with (
        caplog.at_level(logging.DEBUG),
        client.refusals_unlogged(),
        pytest.raises(DestinationRefused),
    ):
        client.validate_url(REFUSED)

    assert _refusal_logs(caplog) == []


def test_after_it_a_refusal_logs_again(caplog: pytest.LogCaptureFixture) -> None:
    with client.refusals_unlogged(), pytest.raises(DestinationRefused):
        client.validate_url(REFUSED)

    with caplog.at_level(logging.DEBUG), pytest.raises(DestinationRefused):
        client.validate_url(REFUSED)

    assert len(_refusal_logs(caplog)) == 1


def test_request_inside_it_still_logs_its_refusal(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with (
        caplog.at_level(logging.DEBUG),
        client.refusals_unlogged(),
        pytest.raises(DestinationRefused),
    ):
        client.request("GET", REFUSED)

    assert len(_refusal_logs(caplog)) == 1


def test_the_flag_is_back_on_after_request_inside_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG), client.refusals_unlogged():
        with pytest.raises(DestinationRefused):
            client.request("GET", REFUSED)
        with pytest.raises(DestinationRefused):
            client.validate_url(REFUSED)

    assert len(_refusal_logs(caplog)) == 1
