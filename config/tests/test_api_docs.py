"""The API reference's document: tags, info, servers, and auth (#578).

The page at /api/v1/docs is the front door of the partner API, so the
document leads with the partner contract, links to the partner docs,
and names the server a copied example should call.
"""

import json
import re
from collections.abc import Iterator
from typing import Any

import pytest
from django.test import Client
from pytest_django.fixtures import Settings

from apps.openapi.schema import render_schema
from config.api import api
from config.api_docs import (
    API_TAGS,
    APP_ONLY,
    PUBLISHED_API_ORIGIN,
    api_servers,
    swagger_settings,
)

OPENAPI_URL = "/api/v1/openapi.json"

# The partner contract's tags first, then the public probes, then the
# OPEN app's operations (ADR 0129).
TAG_ORDER = [
    "partner",
    "log in with open",
    "status",
    "health",
    "ratings",
    "insights",
    "rankings",
    "players",
    "matches",
    "organizers",
    "events",
    "clubs",
    "platform player links",
    "partner applications",
    "notifications",
    "data export",
    "accounts",
]

# Tags whose operations are neither in the partner contract nor public.
NOT_APP_ONLY = {"partner", "log in with open", "status", "health"}

# Every link the description must carry, each checked to resolve when
# it was written (#578).
DESCRIPTION_LINKS = [
    "https://partner.openpb.org/guides/quick-start/",
    "https://partner.openpb.org/guides/integration/#the-steps",
    "https://partner.openpb.org/",
    "https://partner.openpb.org/error-codes/",
    "https://github.com/openpickleball/backend/blob/main/docs/adr/"
    "0121-partner-api-versioning-and-deprecation.md",
    "https://partner.openpb.org/guides/sandbox/",
    "https://status.openpb.org/",
    "https://api.openpb.org/_allauth/openapi.html",
    "https://github.com/openpickleball/.github/blob/main/SECURITY.md",
]


def _document(client: Client) -> dict[str, Any]:
    response = client.get(OPENAPI_URL)
    assert response.status_code == 200
    document: dict[str, Any] = response.json()
    return document


def _operations(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        operation
        for path_item in document["paths"].values()
        for operation in path_item.values()
    ]


def test_tags_are_declared_in_order(client: Client) -> None:
    assert [tag["name"] for tag in _document(client)["tags"]] == TAG_ORDER


def test_declared_tags_are_the_tags_in_use(client: Client) -> None:
    document = _document(client)
    used = {tag for operation in _operations(document) for tag in operation["tags"]}

    assert {tag["name"] for tag in document["tags"]} == used


def test_every_tag_has_a_one_line_description() -> None:
    for tag in API_TAGS:
        description = tag["description"]
        assert description.endswith("."), tag["name"]
        assert "\n" not in description, tag["name"]


def test_the_log_in_tag_names_every_partner_operation(client: Client) -> None:
    document = _document(client)
    (description,) = [
        tag["description"]
        for tag in document["tags"]
        if tag["name"] == "log in with open"
    ]
    for path, item in document["paths"].items():
        for method, operation in item.items():
            if operation["tags"] != ["log in with open"]:
                continue
            if any("PartnerAuth" in entry for entry in operation["security"]):
                assert f"{method.upper()} {path}" in re.findall(
                    r"[A-Z]+ /api/v1/[a-z-/]+", description
                )


def test_app_only_tags_say_so() -> None:
    for tag in API_TAGS:
        if tag["name"] in NOT_APP_ONLY:
            assert APP_ONLY not in tag["description"], tag["name"]
        else:
            assert tag["description"].endswith(" " + APP_ONLY), tag["name"]


def test_every_partner_operation_takes_partner_auth(client: Client) -> None:
    partner = [
        operation
        for operation in _operations(_document(client))
        if "partner" in operation["tags"]
    ]

    assert partner
    for operation in partner:
        schemes = {name for item in operation["security"] for name in item}
        assert schemes == {"PartnerAuth"}, operation["operationId"]


def test_the_description_links_the_partner_docs(client: Client) -> None:
    description = _document(client)["info"]["description"]
    links = re.findall(r"\]\((\S+?)\)", description)

    assert links == DESCRIPTION_LINKS


def test_the_description_keeps_the_promises(client: Client) -> None:
    description = _document(client)["info"]["description"]

    assert "No OPEN rating is live yet" in description
    assert "`demonstration: true`" in description
    assert "reliability" in description
    assert "six months" in description
    assert "Try it out" in description
    assert "Authorize" in description


OLD_LABEL = re.compile(
    r"demonstration (rating|value|label|prediction|number)s?", re.IGNORECASE
)


def _texts(node: object, path: str = "") -> Iterator[tuple[str, str]]:
    """Every ``description`` and ``summary`` text, with where it is."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("description", "summary") and isinstance(value, str):
                yield f"{path}/{key}", " ".join(value.split())
            else:
                yield from _texts(value, f"{path}/{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _texts(value, f"{path}/{index}")


def test_no_text_calls_a_rating_a_demonstration(client: Client) -> None:
    texts = list(_texts(_document(client)))
    found = [path for path, text in texts if OLD_LABEL.search(text)]

    assert len(texts) > 100
    assert not found, (
        "Readers see 'Pilot rating' once PILOT_OPEN is on, and this document "
        "does not change with it. Use words that are true before and after, "
        f"such as 'No OPEN rating is live yet': {found}"
    )


def test_info_names_the_contact_and_license(client: Client) -> None:
    info = _document(client)["info"]

    assert info["contact"] == {
        "name": "OPEN",
        "url": "https://github.com/openpickleball/.github/blob/main/SUPPORT.md",
    }
    assert "email" not in info["contact"]
    assert info["license"] == {
        "name": "Apache-2.0",
        "url": "https://www.apache.org/licenses/LICENSE-2.0",
    }


def test_servers_follow_backend_url(client: Client, settings: Settings) -> None:
    settings.BACKEND_URL = "https://api.example.org"

    assert _document(client)["servers"] == [{"url": "https://api.example.org"}]


def test_no_server_without_backend_url(client: Client, settings: Settings) -> None:
    settings.BACKEND_URL = ""

    assert _document(client)["servers"] == []


def test_api_servers() -> None:
    assert api_servers("https://api.example.org") == [
        {"url": "https://api.example.org"}
    ]
    assert api_servers("") == []


def test_the_committed_document_names_production(settings: Settings) -> None:
    settings.BACKEND_URL = ""

    assert json.loads(render_schema())["servers"] == [{"url": PUBLISHED_API_ORIGIN}]
    assert PUBLISHED_API_ORIGIN == "https://api.openpb.org"


def test_partner_auth_stays_a_bearer_scheme(client: Client) -> None:
    scheme = _document(client)["components"]["securitySchemes"]["PartnerAuth"]

    assert scheme["type"] == "http"
    assert scheme["scheme"] == "bearer"
    assert set(scheme) == {"type", "scheme", "description"}


def test_partner_auth_says_how_to_get_a_token(client: Client) -> None:
    description = _document(client)["components"]["securitySchemes"]["PartnerAuth"][
        "description"
    ]

    for needle in (
        "POST /oauth/token/",
        "client_credentials",
        "scope",
        "PKCE",
        "On the API reference page (/api/v1/docs), choose Authorize",
        "never in storage",
    ):
        assert needle in description, needle
    # A plain-text link: compare whole URLs, never a substring.
    links = set(re.findall(r"https://\S+", description))
    assert {
        "https://partner.openpb.org/guides/integration/#2-get-an-access-token"
    } <= links


@pytest.mark.parametrize("name", ["SessionAuth", "SessionTokenAuth"])
def test_session_schemes_are_for_the_open_app(client: Client, name: str) -> None:
    scheme = _document(client)["components"]["securitySchemes"][name]

    assert scheme["description"].startswith("OPEN app only.")


def test_the_api_uses_opens_docs_page() -> None:
    assert type(api.docs).__name__ == "OpenSwagger"


PRODUCTION_SETTINGS = {
    "layout": "BaseLayout",
    "deepLinking": True,
    "url": "/doc.json",
    "docExpansion": "none",
    "filter": True,
    "displayRequestDuration": True,
    "defaultModelsExpandDepth": -1,
    "tryItOutEnabled": False,
    "supportedSubmitMethods": ["get"],
}


def test_production_tries_get_only(settings: Settings) -> None:
    settings.DEBUG = False
    settings.OPEN_SANDBOX = False

    assert swagger_settings("/doc.json") == PRODUCTION_SETTINGS


@pytest.mark.parametrize(
    ("debug", "sandbox"), [(True, False), (False, True), (True, True)]
)
def test_debug_and_the_sandbox_try_every_method(
    settings: Settings, debug: bool, sandbox: bool
) -> None:
    settings.DEBUG = debug
    settings.OPEN_SANDBOX = sandbox
    expected = dict(PRODUCTION_SETTINGS)
    del expected["supportedSubmitMethods"]

    assert swagger_settings("/doc.json") == expected


@pytest.mark.parametrize("debug", [True, False])
def test_authorization_is_never_kept(settings: Settings, debug: bool) -> None:
    settings.DEBUG = debug

    assert "persistAuthorization" not in swagger_settings("/doc.json")


@pytest.mark.django_db
def test_the_account_document_links_back(client: Client) -> None:
    description = client.get("/_allauth/openapi.json").json()["info"]["description"]

    # Markdown link targets, compared whole, never as substrings.
    links = set(re.findall(r"\]\((\S+?)\)", description))

    assert {
        "https://api.openpb.org/api/v1/docs",
        "https://partner.openpb.org/",
    } <= links
    assert "only GET requests" in description
