"""The request body limit of the profile picture upload (#169, ADR 0107)
and the Club picture upload (#885, ADR 0172), modeled on the CSV results upload's (``apps.matches.upload_limits``).

Django parses a multipart body, and spools its files to disk, before the
view runs. So ``PictureBodyLimitMiddleware``, for a POST to an upload
route only, refuses a declared ``Content-Length`` over
``MAX_REQUEST_BYTES`` (the picture limit plus a fixed allowance for the
multipart framing) with the 413 ``ErrorResponse`` before any byte of the
body is read, signed in or not. Otherwise it puts ``PictureUploadHandler``
first in the request's upload handlers, so a file that streams past
``MAX_UPLOAD_BYTES`` stops with the same 413. ``process_upload`` checks
the size again.

The middleware comes before every middleware that may read the body
(``CsrfViewMiddleware``), and answers no other route.
"""

import re
from collections.abc import Callable
from typing import Final

from django.core.files.uploadhandler import FileUploadHandler
from django.http import HttpRequest, HttpResponseBase, JsonResponse
from ninja.errors import HttpError

from apps.players.pictures import MAX_UPLOAD_BYTES, PICTURE_TOO_LARGE_MESSAGE

MULTIPART_ALLOWANCE: Final = 65_536
MAX_REQUEST_BYTES: Final = MAX_UPLOAD_BYTES + MULTIPART_ALLOWANCE

# Only the two upload routes: a path that matches takes 5 MiB, not the
# general limit.
UPLOAD_PATH: Final = re.compile(r"/api/v1/(me/player|clubs/[^/]+)/picture/?")
TOO_LARGE_STATUS: Final = 413


def is_upload(request: HttpRequest) -> bool:
    """Whether ``request`` is a POST to a picture upload route."""
    return request.method == "POST" and bool(UPLOAD_PATH.fullmatch(request.path_info))


def _too_large() -> JsonResponse:
    """The 413 ``ErrorResponse``, as ``config.api_errors`` gives it."""
    return JsonResponse(
        {"code": "too_large", "message": PICTURE_TOO_LARGE_MESSAGE, "errors": []},
        status=TOO_LARGE_STATUS,
    )


class PictureUploadHandler(FileUploadHandler):
    """Stops an uploaded file once it passes ``MAX_UPLOAD_BYTES``."""

    def receive_data_chunk(self, raw_data: bytes, start: int) -> bytes:
        if start + len(raw_data) > MAX_UPLOAD_BYTES:
            raise HttpError(TOO_LARGE_STATUS, PICTURE_TOO_LARGE_MESSAGE)
        return raw_data

    def file_complete(self, file_size: int) -> None:
        return None


class PictureBodyLimitMiddleware:
    """Limits the body of a POST to a picture upload route."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        if is_upload(request):
            try:
                declared = int(request.META.get("CONTENT_LENGTH") or 0)
            except ValueError:
                declared = 0
            if declared > MAX_REQUEST_BYTES:
                return _too_large()
            request.upload_handlers = [
                PictureUploadHandler(request),
                *request.upload_handlers,
            ]
        return self.get_response(request)
