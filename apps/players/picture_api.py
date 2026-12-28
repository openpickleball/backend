"""What the profile picture and Club picture operations and admin pages share
(#169, #885): the answer of a stored picture, and the errors of an upload.

A caller checks who may see the picture first. Nothing here holds a
picture key but the storage read, and no error names one.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Final, Literal

from django.http import Http404, HttpRequest, HttpResponse
from django.utils.http import parse_etags
from ninja.errors import HttpError
from ninja.errors import ValidationError as NinjaValidationError

from apps.players import pictures

PictureSize = Literal["128", "512"]
_CACHE_CONTROL: Final = "private, no-cache"
# The ``openapi_extra`` of an operation that returns a picture.
WEBP_RESPONSE: Final[dict[str, Any]] = {
    "responses": {
        200: {
            "description": "The picture, a square WebP image.",
            "content": {
                "image/webp": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    }
}


def picture_response(
    request: HttpRequest, *, key: str, version: str, size: PictureSize
) -> HttpResponse:
    """One size of the picture with ``key``, or a 304 without reading the
    storage when ``If-None-Match`` names it.

    Call it only after the visibility check. 404 for a missing object and
    503 when the storage fails.
    """
    etag = f'"{version}-{size}"'
    if _matches_etag(request, etag):
        response = HttpResponse(status=304)
    else:
        try:
            data = pictures.read_object(key, int(size))
        except FileNotFoundError:
            raise Http404 from None
        except pictures.PictureStorageError:
            raise HttpError(503, pictures.STORAGE_FAILED_MESSAGE) from None
        response = HttpResponse(data, content_type=pictures.CONTENT_TYPE)
    response["Cache-Control"] = _CACHE_CONTROL
    response["ETag"] = etag
    response["X-Content-Type-Options"] = "nosniff"
    return response


def review_response(key: str) -> HttpResponse:
    """The large picture with ``key``, for a moderator's admin page, which
    checks the moderator first. Never kept by the browser."""
    try:
        data = pictures.read_object(key, pictures.SIZES[1])
    except FileNotFoundError:
        raise Http404 from None
    except pictures.PictureStorageError:
        return HttpResponse(
            pictures.STORAGE_FAILED_MESSAGE,
            status=503,
            content_type="text/plain; charset=utf-8",
        )
    response = HttpResponse(data, content_type=pictures.CONTENT_TYPE)
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _matches_etag(request: HttpRequest, etag: str) -> bool:
    """Whether ``If-None-Match`` names ``etag``, by weak comparison over
    the whole list (RFC 9110 13.1.2), or is ``*``."""
    tags = parse_etags(request.headers.get("If-None-Match", ""))
    if "*" in tags:
        return True

    def opaque(tag: str) -> str:
        return tag.removeprefix("W/")

    return opaque(etag) in {opaque(tag) for tag in tags}


@contextmanager
def upload_errors() -> Iterator[None]:
    """Answer a refused upload: 413 for a file that is too large, 422 for
    one that is not an accepted picture, and 503 when the storage fails."""
    try:
        yield
    except pictures.PictureTooLarge:
        raise HttpError(413, pictures.PICTURE_TOO_LARGE_MESSAGE) from None
    except pictures.PictureRefused:
        raise NinjaValidationError(
            [
                {
                    "loc": ("file", "file"),
                    "type": "invalid",
                    "msg": pictures.NOT_A_PICTURE_MESSAGE,
                }
            ]
        ) from None
    except pictures.PictureStorageError:
        raise HttpError(503, pictures.STORAGE_FAILED_MESSAGE) from None
