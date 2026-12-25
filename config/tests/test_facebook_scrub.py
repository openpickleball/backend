"""The Graph API takes the app secret, the code, and the access token in
the query of its URLs (#178, ADR 0151). A log record that names such a URL
is written, and sent to Sentry, without them. Made-up data only.
"""

import json
import logging
from urllib.parse import urlencode

import pytest

from config import logging as open_logging
from config import sentry as open_sentry

SECRETS = {
    "client_secret": "0123456789abcdef0123456789abcdef",
    "code": "AQDmade_up-code.7Zq#_=_",
    "access_token": "EAAmadeUpToken7Zq0ZD",
    "appsecret_proof": "fedcba9876543210" * 4,
}
GRAPH = "graph.facebook.com"
TOKEN_PATH = "/v26.0/oauth/access_token?" + urlencode(
    {
        "redirect_uri": "https://app.example.org/_allauth/accounts/facebook/login/callback/",
        "grant_type": "authorization_code",
        "code": SECRETS["code"],
        "client_id": "100200300400500",
        "client_secret": SECRETS["client_secret"],
    }
)
PROFILE_PATH = "/v26.0/me?" + urlencode(
    {
        "fields": "id,email",
        "access_token": SECRETS["access_token"],
        "appsecret_proof": SECRETS["appsecret_proof"],
    }
)


# The messages requests and urllib3 build from a URL.
@pytest.mark.parametrize("path", [TOKEN_PATH, PROFILE_PATH], ids=["token", "profile"])
@pytest.mark.parametrize(
    "template",
    [
        f"400 Client Error: Bad Request for url: https://{GRAPH}%s",
        f"HTTPSConnectionPool(host='{GRAPH}', port=443): Max retries exceeded "
        "with url: %s (Caused by ConnectTimeoutError())",
        f'https://{GRAPH}:443 "GET %s HTTP/1.1" 400 None',
    ],
    ids=["status", "connection", "debug"],
)
def test_a_record_that_names_a_graph_url_loses_its_secrets(
    template: str, path: str
) -> None:
    record = logging.LogRecord(
        "made.up", logging.WARNING, __file__, 1, template, (path,), None
    )
    message = template % path
    values = [v for v in SECRETS.values() if urlencode({"": v})[1:] in message]
    assert len(values) == 2

    written = json.loads(open_logging.JsonFormatter().format(record))["message"]

    for text in (written, open_sentry.scrub_text(message)):
        assert not [v for v in values if v in text or urlencode({"": v})[1:] in text]
