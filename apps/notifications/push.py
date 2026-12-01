"""Sending web push (issue #369, ADR 0075 items 8 to 11)."""

from apps.outbound_http.client import OutboundResponse, request


def _post(url: str, headers: dict[str, str], body: bytes) -> OutboundResponse:
    """POST through the outbound client (a seam tests replace)."""
    return request("POST", url, headers=headers, body=body)
