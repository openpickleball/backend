"""Client ID metadata documents of AI assistants (issue #943, ADR 0159).

Some assistants have no client id of their own to give OPEN. Their client id
is the web address of a small public JSON document that lists their return
addresses. OPEN takes one only when a moderator asks for it
(``apps.partners.approval.read_client_document``): the one exact address is
read once, through ``apps.outbound_http``, and becomes the client id of that
ordinary application. No sign-in request ever reads one, and
django-oauth-toolkit's own feature (``CIMD_ENABLED``) is off.

Every refusal is ``DocumentRefused`` with fixed text, which never repeats a
value of the address or the document.
"""

import json
from typing import Any, Final
from urllib.parse import unquote, urlsplit

from apps.outbound_http.client import (
    DestinationRefused,
    OutboundHTTPError,
    OutboundResponse,
    count_refusal,
    request,
    validate_url,
)

# As the client_id column takes.
MAX_ADDRESS_LENGTH: Final = 255
MAX_DOCUMENT_BYTES: Final = 16 * 1024
MAX_RETURN_ADDRESSES: Final = 10

ADDRESS_MESSAGE: Final = (
    "Give the document's exact https address: at most 255 characters, with a "
    "path, a lower case host, and no query, fragment, credentials, or dot "
    "segment."
)
NOT_READ: Final = "The document could not be read at its address."
NOT_200: Final = (
    "The document's address must answer with status 200. A redirect is not followed."
)
TOO_LARGE: Final = "The document is too large: at most 16 KiB."
NOT_AN_OBJECT: Final = "The document is not a JSON object."
OTHER_CLIENT_ID: Final = "The document's client_id is not its own exact address."
NOT_PUBLIC: Final = (
    "The document must name the token endpoint auth method none, and no client secret."
)
RETURN_ADDRESSES: Final = (
    "The document must list 1 to 10 return addresses, every one https, with a "
    "host and no fragment, credentials, or space."
)


class DocumentRefused(ValueError):
    """A document OPEN does not take. Fixed text."""


def is_document_address(value: str) -> bool:
    """Whether ``value``, a client id, is the address of a document. Every
    other client id is one that OPEN or staff made up."""
    return value.startswith("https://")


def _is_printable_ascii(value: str) -> bool:
    """Whether ``value`` is ASCII with no space, control, or backslash, which
    some parsers read as a slash."""
    return all("!" <= char <= "~" and char != "\\" for char in value)


def address_problem(address: str) -> str | None:
    """Why ``address`` cannot be a document's, as fixed text, or None. Reads
    nothing. A client id is compared as the whole string, so an address that
    could be written another way is refused. Counts a refused destination, so
    call it once for each address somebody gives."""
    if (
        len(address) > MAX_ADDRESS_LENGTH
        or not is_document_address(address)
        or not _is_printable_ascii(address)
        or "?" in address
        or "#" in address
    ):
        return ADDRESS_MESSAGE
    try:
        validate_url(address)
    except DestinationRefused as refused:
        count_refusal(refused)
        return ADDRESS_MESSAGE
    except OutboundHTTPError:
        return ADDRESS_MESSAGE
    parts = urlsplit(address)
    segments = unquote(parts.path).split("/")
    if (
        parts.path in ("", "/")
        or parts.netloc != parts.netloc.lower()
        or "." in segments
        or ".." in segments
    ):
        return ADDRESS_MESSAGE
    return None


def _get(address: str) -> OutboundResponse:
    """The one request a document is read with. Tests replace it."""
    return request("GET", address, headers={"Accept": "application/json"})


def read_document(address: str) -> tuple[str, ...]:
    """Read the document at ``address`` and return its return addresses, each
    once. Call it with no transaction open: it waits for another host.

    Raises ``DocumentRefused`` for an address or a document that breaks a
    rule. One bad return address refuses the whole document.
    """
    problem = address_problem(address)
    if problem is not None:
        raise DocumentRefused(problem)
    try:
        response = _get(address)
    except (OutboundHTTPError, ValueError):
        raise DocumentRefused(NOT_READ) from None
    if response.status != 200:
        raise DocumentRefused(NOT_200)
    if len(response.body) > MAX_DOCUMENT_BYTES:
        raise DocumentRefused(TOO_LARGE)
    return _return_addresses(_parsed(response.body), address)


def _parsed(body: bytes) -> dict[str, Any]:
    try:
        document = json.loads(body)
    except (ValueError, RecursionError):
        # Not JSON, not text, or nested too deep.
        raise DocumentRefused(NOT_AN_OBJECT) from None
    if not isinstance(document, dict):
        raise DocumentRefused(NOT_AN_OBJECT)
    return document


def _return_addresses(document: dict[str, Any], address: str) -> tuple[str, ...]:
    if document.get("client_id") != address:
        raise DocumentRefused(OTHER_CLIENT_ID)
    if (
        document.get("token_endpoint_auth_method") != "none"
        or "client_secret" in document
    ):
        raise DocumentRefused(NOT_PUBLIC)
    uris = document.get("redirect_uris")
    if (
        not isinstance(uris, list)
        or not 1 <= len(uris) <= MAX_RETURN_ADDRESSES
        or not all(_is_return_address(uri) for uri in uris)
    ):
        raise DocumentRefused(RETURN_ADDRESSES)
    return tuple(dict.fromkeys(uris))


def _is_return_address(uri: object) -> bool:
    if (
        not isinstance(uri, str)
        or not uri.startswith("https://")
        or not _is_printable_ascii(uri)
        or "#" in uri
    ):
        return False
    try:
        parts = urlsplit(uri)
        # A port that is no number, or out of range, raises when read.
        return bool(parts.hostname) and "@" not in parts.netloc and parts.port != 0
    except ValueError:
        return False
