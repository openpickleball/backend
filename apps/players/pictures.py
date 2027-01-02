"""Player profile pictures (#169, ADR 0107), and the processing, storage,
deletion, and sweep that Club pictures share (#885, ADR 0172,
``apps.clubs.club_pictures``).

Only the player sets their own picture (``set_picture``), never before 18
or with no birth year and month, and never while a moderator blocked
uploads. The player removes it (``remove_picture``) and a moderator removes
it from a Picture Report (``moderator_remove_picture``). Each records one
Audit Event naming the field ``picture`` and who acted, never the key,
version, or URL. Only a moderator's removal (or block) closes the open
Picture Reports on the player: a replace, and the player's own removal,
leave them open, so a new upload never dodges a report.

The stored objects of both live in the ``profile_pictures`` storage under
``pictures/<key>/<size>.webp``. New objects are written before the
transaction that names them; a transaction that fails deletes them again
(best effort, and the sweep deletes what is left). A replaced or removed
key gets a ``PictureDeletion`` row in the same transaction, and the
``delete_removed_pictures`` task deletes its objects after commit. The
key and the version are random (``secrets.token_hex``) and hold no row
id, OPEN Code, or name; the key never leaves the server.

Lock order: the acting Account ``FOR KEY SHARE`` (``hold_active_account``),
then the Player ``FOR UPDATE``, then its report rows, as Account deletion
takes the Account, the Player, then report rows (ADR 0048).

``process_upload`` turns an uploaded file into the stored images: it
accepts only what Pillow decodes as one frame of JPEG, PNG, or WebP,
within ``MAX_UPLOAD_BYTES`` and ``MAX_PIXELS``, and never reads the file
name or content type. It limits the work too, not only the size: a JPEG of
more than ``MAX_JPEG_SCANS`` scans is refused before any pixel loads, and
a decode that is still reading after ``MAX_DECODE_SECONDS`` is refused.
It shrinks first (a JPEG decodes at a reduced
scale, and the centered square is reduced band by band to under
``2 * _WORKING_SIDE`` pixels), then applies the EXIF orientation,
converts to sRGB from an ICC profile that fits (dropping one that does
not), and encodes
WebP at each of ``SIZES`` from a new image built from the pixels alone, so
no EXIF (GPS included), XMP, ICC profile, comment, or appended data
survives. The original is never stored. Every refusal is
``PictureRefused`` (or ``PictureTooLarge``) with fixed text that never
echoes the file name or its contents.
"""

import io
import logging
import re
import secrets
import struct
import time
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import IO, TYPE_CHECKING, Final

from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.auth.models import AnonymousUser
from django.core.files.base import ContentFile
from django.core.files.storage import Storage, storages
from django.db import transaction
from django.utils import timezone
from PIL import Image, ImageCms, UnidentifiedImageError

from apps.accounts.locks import hold_active_account
from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.clubs.models import Club
from apps.players.models import PictureDeletion, PictureReport, Player
from apps.players.ownership import (
    NotOwnPlayer,
    lock_own_player,
    refuse_unless_owner,
)
from apps.players.services import is_name_format_locked
from config import service_calls
from config.service_calls import Result, Service

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES: Final = 5 * 1024 * 1024
MAX_PIXELS: Final = 25_000_000
# Each scan of a progressive JPEG is one more pass over the whole picture,
# and can take as little as ten bytes. Encoders write about 10, and 18 for
# CMYK. Pillow has no such limit.
MAX_JPEG_SCANS: Final = 32
# Well under gunicorn's ``timeout`` (``gunicorn.conf.py``), which kills the
# worker.
MAX_DECODE_SECONDS: Final = 10
SIZES: Final = (128, 512)
FORMATS: Final = ("JPEG", "PNG", "WEBP")
# What Pillow calls a JPEG: an MPO is one with more pictures after it.
_JPEG_FORMATS: Final = frozenset({"JPEG", "MPO"})
WEBP_QUALITY: Final = 85
CONTENT_TYPE: Final = "image/webp"

# Pillow warns past this many pixels and refuses past twice as many. The
# warning is an error here (``process_upload``), so a decompression bomb is
# refused from its header, before any pixel loads. Pillow reads the limit
# at each open, and nothing else in OPEN decodes images.
Image.MAX_IMAGE_PIXELS = MAX_PIXELS

# Fixed texts, never the file name or contents (ADR 0005).
NOT_A_PICTURE_MESSAGE: Final = (
    "Upload a JPEG, PNG, or WebP picture of one frame and at most 25 megapixels."
)
PICTURE_TOO_LARGE_MESSAGE: Final = "The picture must be at most 5 MiB."

# What Pillow raises for a file it cannot or will not decode. Nothing
# broader: any other error is a bug and goes to the error report.
_DECODE_ERRORS: Final = (
    UnidentifiedImageError,
    Image.DecompressionBombError,
    Image.DecompressionBombWarning,
    OSError,
    SyntaxError,
    ValueError,
    EOFError,
    struct.error,
)
_ALPHA_MODES: Final = frozenset({"RGBA", "LA", "PA", "RGBa", "La"})


class PictureRefused(ValueError):
    """The upload is not a picture OPEN accepts. Fixed text."""

    def __init__(self, message: str = NOT_A_PICTURE_MESSAGE) -> None:
        super().__init__(message)


class PictureTooLarge(PictureRefused):
    """The upload is over ``MAX_UPLOAD_BYTES``. Fixed text."""

    def __init__(self) -> None:
        super().__init__(PICTURE_TOO_LARGE_MESSAGE)


# The time a decode is measured with.
_clock = time.monotonic


class _TimedFile(io.BytesIO):
    """The upload's bytes, which Pillow can read for ``MAX_DECODE_SECONDS``.

    Pillow reads a JPEG or PNG a block at a time while it decodes, so a
    slow decode stops at its next block. It decodes a WebP in one call
    after the last read, which this cannot stop: ``MAX_PIXELS`` limits it.
    """

    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self._deadline = _clock() + MAX_DECODE_SECONDS

    def read(self, size: int | None = -1, /) -> bytes:
        if _clock() > self._deadline:
            raise PictureRefused
        return super().read(size)


# A JPEG marker other than fill (FF), a stuffed byte (00), TEM (01), and the
# restarts (D0 to D7), which carry no length.
_JPEG_MARKER: Final = re.compile(rb"\xff([^\x00\x01\xd0-\xd7\xff])")
_JPEG_SOI: Final = 0xD8
_JPEG_EOI: Final = 0xD9
_JPEG_SOS: Final = 0xDA


def _jpeg_scans(data: bytes) -> int:
    """How many scans the first picture in the JPEG ``data`` has, or
    ``MAX_JPEG_SCANS + 1`` when it has more.

    Steps from marker to marker as libjpeg does, over each segment by its
    length, so a thumbnail inside a segment and anything after the end of
    the picture (an MPO's other frames, a phone's short video) do not
    count. No scan can hide from it: libjpeg also finds the next marker
    after any data that it does not expect.
    """
    scans = 0
    position = 0
    while (marker := _JPEG_MARKER.search(data, position)) is not None:
        position = marker.end()
        kind = marker[1][0]
        if kind == _JPEG_SOI:
            continue
        if kind == _JPEG_EOI:
            break
        if kind == _JPEG_SOS:
            scans += 1
            if scans > MAX_JPEG_SCANS:
                break
        # The length counts its own two bytes. libjpeg takes less as two.
        position += max(2, int.from_bytes(data[position : position + 2]))
    return scans


def process_upload(file: IO[bytes]) -> dict[int, bytes]:
    """The stored WebP images of ``file``, by size, or ``PictureRefused``.

    Shrinks first: after the header checks, a JPEG decodes at a reduced
    scale, and the centered square is reduced band by band by a whole
    factor, to under ``2 * _WORKING_SIDE`` (2048) pixels and at least
    ``_WORKING_SIDE`` (twice the largest stored size) when it was that
    large, before orientation, colour conversion, and alpha work, so no
    full-size copy of the picture is ever made.
    """
    data = file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise PictureTooLarge
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(_TimedFile(data), formats=FORMATS) as image:
                # An MPO (a phone photo with a gain map or depth image) is
                # a JPEG whose first frame is the photo: only that loads.
                # Any other picture of more than one frame is animated.
                if image.format != "MPO" and getattr(image, "n_frames", 1) != 1:
                    raise PictureRefused
                width, height = image.size
                # From the header, before any pixel loads.
                if width < 1 or height < 1 or width * height > MAX_PIXELS:
                    raise PictureRefused
                if image.format in _JPEG_FORMATS and _jpeg_scans(data) > MAX_JPEG_SCANS:
                    raise PictureRefused
                _draft(image)
                image.load()
                profile = image.info.get("icc_profile")
                turn = _ORIENTATION.get(image.getexif().get(_ORIENTATION_TAG, 1))
                small = _reduced_square(image)
            if turn is not None:
                small = small.transpose(turn)
            converted = _to_srgb(small, profile)
            return {size: _encode(converted, size) for size in SIZES}
    except PictureRefused:
        raise
    except _DECODE_ERRORS:
        raise PictureRefused from None


# The smallest side the shrink keeps, twice the largest stored size; the
# shrunk square is under twice this.
_WORKING_SIDE: Final = 2 * max(SIZES)
# Rows of the source reduced at a time, as a multiple of the factor.
_BAND_ROWS: Final = 64
_ORIENTATION_TAG: Final = 0x0112
_ORIENTATION: Final = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


def _draft(image: Image.Image) -> None:
    """Ask a JPEG to decode at the smallest scale that keeps the square
    at least ``_WORKING_SIDE`` pixels. Other formats ignore it."""
    if image.format not in _JPEG_FORMATS:
        return
    width, height = image.size
    side = min(width, height)
    if side <= _WORKING_SIDE:
        return
    image.draft(
        image.mode,
        (-(-width * _WORKING_SIDE // side), -(-height * _WORKING_SIDE // side)),
    )


def _reduced_square(image: Image.Image) -> Image.Image:
    """The centered square of the loaded ``image``, shrunk by a whole
    factor to under ``2 * _WORKING_SIDE`` pixels, in an 8-bit mode.

    Works on bands of rows, so only small copies are ever made.
    """
    width, height = image.size
    side = min(width, height)
    left = (width - side) // 2
    top = (height - side) // 2
    factor = max(1, side // _WORKING_SIDE)
    out_side = -(-side // factor)
    band = factor * _BAND_ROWS
    result: Image.Image | None = None
    for row in range(0, side, band):
        rows = min(band, side - row)
        piece = _eight_bit(image.crop((left, top + row, left + side, top + row + rows)))
        if factor > 1:
            piece = piece.reduce(factor)
        if result is None:
            result = Image.new(piece.mode, (out_side, out_side))
        result.paste(piece, (0, row // factor))
    if result is None:  # pragma: no cover - the header check makes side >= 1
        raise PictureRefused
    return result


def _eight_bit(image: Image.Image) -> Image.Image:
    """``image`` in L, LA, RGB, RGBA, or CMYK."""
    if image.mode in {"L", "LA", "RGB", "RGBA", "CMYK"}:
        return image
    if image.mode.startswith("I"):
        # 16-bit and integer greys: scale to 8 bits.
        return image.point(lambda value: value / 256).convert("L")
    return image.convert("RGBA" if _has_alpha(image) else "RGB")


def _has_alpha(image: Image.Image) -> bool:
    return image.mode in _ALPHA_MODES or (
        image.mode == "P" and "transparency" in image.info
    )


def _to_srgb(image: Image.Image, profile: bytes | None) -> Image.Image:
    """``image`` in RGB or RGBA, converted to sRGB from its ICC ``profile``."""
    alpha = _has_alpha(image)
    if profile and image.mode in {"RGB", "RGBA", "CMYK"}:
        converted = _profile_to_srgb(image, profile)
        if converted is not None:
            if alpha:
                converted.putalpha(image.getchannel("A"))
            return converted
        # A profile that does not fit the pixels: convert them plainly.
    return image.convert("RGBA" if alpha else "RGB")


def _profile_to_srgb(image: Image.Image, profile: bytes) -> Image.Image | None:
    """``image`` as RGB, converted to sRGB from ``profile``, or None.

    None when the profile cannot be read or does not fit the pixels (a
    LAB profile on RGB, an RGB profile on CMYK): the caller then
    converts plainly, which never fails.
    """
    source_mode = "CMYK" if image.mode == "CMYK" else "RGB"
    try:
        source = ImageCms.ImageCmsProfile(io.BytesIO(profile))
        target = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
        transform = ImageCms.buildTransform(source, target, source_mode, "RGB")
    except (ImageCms.PyCMSError, OSError, TypeError, ValueError):
        return None
    return transform.apply(image.convert(source_mode))


def _encode(square: Image.Image, size: int) -> bytes:
    """``square`` at ``size`` pixels as WebP, from its pixels alone."""
    resized = square.resize((size, size), Image.Resampling.LANCZOS)
    # A new image from the pixel bytes: no info, EXIF, or profile of the
    # upload can reach the encoder.
    clean = Image.frombytes(resized.mode, resized.size, resized.tobytes())
    buffer = io.BytesIO()
    clean.save(buffer, "WEBP", quality=WEBP_QUALITY)
    return buffer.getvalue()


# Storage.

STORAGE_ALIAS: Final = "profile_pictures"
PREFIX: Final = "pictures"
_KEY: Final = re.compile(r"[0-9a-f]{32}")


# What S3 calls a request over its limit, with 400 or 503 as the status.
_RATE_LIMIT_CODES: Final = frozenset(
    {
        "SlowDown",
        "Throttling",
        "ThrottlingException",
        "TooManyRequests",
        "RequestLimitExceeded",
    }
)

# What S3 calls an object that does not exist. A HEAD answer has no body, so
# botocore uses the status. Any other 404, such as NoSuchBucket, is a fault.
_NO_OBJECT_CODES: Final = frozenset({"404", "NoSuchKey", "NotFound"})

STORAGE_FAILED_MESSAGE: Final = "The picture storage is not available."


class PictureStorageError(OSError):
    """A picture storage call failed. Fixed text: a storage error's own
    text (botocore's holds the object URL) never leaves this module."""

    def __init__(self) -> None:
        super().__init__(STORAGE_FAILED_MESSAGE)


def picture_storage() -> Storage:
    """The ``profile_pictures`` storage from settings."""
    return storages[STORAGE_ALIAS]


def object_name(key: str, size: int) -> str:
    """The storage name of one size of the picture with ``key``."""
    if not _KEY.fullmatch(key) or size not in SIZES:
        raise ValueError("Not a picture key or size.")
    return f"{PREFIX}/{key}/{size}.webp"


def is_key(value: str) -> bool:
    """Whether ``value`` has the form of a picture key."""
    return _KEY.fullmatch(value) is not None


def _result(failure: Exception | None) -> Result | None:
    """How a storage call went, for the Services tab (#820)."""
    from botocore import exceptions as botocore
    from s3transfer.exceptions import RetriesExceededError

    match failure:
        case None | FileNotFoundError():
            return Result.SUCCESS
        case botocore.ClientError():
            code = failure.response.get("Error", {}).get("Code")
            status = failure.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if code in _RATE_LIMIT_CODES:
                return Result.RATE_LIMITED
            if not isinstance(status, int):
                return None
            # A missing object is a normal answer.
            if status == 404 and code in _NO_OBJECT_CODES:
                return Result.SUCCESS
            return service_calls.result_of_status(status, failed=True)
        # A download that stalled or broke.
        case RetriesExceededError(last_exception=Exception() as cause):
            return _result(cause)
        # Timeouts come first: botocore's are also its HTTPClientError. Never
        # match OSError, which FileNotFoundError and PictureStorageError are.
        case (
            botocore.ConnectTimeoutError()
            | botocore.ReadTimeoutError()
            | TimeoutError()
        ):
            return Result.TIMEOUT
        case (
            botocore.HTTPClientError()
            | botocore.ConnectionError()
            | botocore.IncompleteReadError()
            | ConnectionError()
        ):
            return Result.NO_CONNECTION
    return None


def _counted_call[**P, T](call: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Run one storage ``call`` and count it, then return or raise what it
    did.

    The count is outside the ``except`` block, so an error raised there never
    carries the storage's own, whose text can hold the object URL. A soft
    time limit covers a whole task, so it says nothing about one call.
    """
    began = service_calls.clock()
    failure: Exception | None = None
    try:
        value = call(*args, **kwargs)
    except (PictureStorageError, SoftTimeLimitExceeded):
        raise
    except Exception as error:
        failure = error
    took = service_calls.clock() - began
    service_calls.record(Service.PICTURES, _result(failure), took)
    if failure is not None:
        raise failure
    return value


def _storage_call[**P, T](call: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Run one storage ``call`` and count it. ``_cleanup_call`` says what it
    raises."""
    return _cleanup_call(lambda: _counted_call(call, *args, **kwargs))


def _cleanup_call[**P, T](call: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Run one storage ``call`` without counting it; any error but a missing
    object becomes ``PictureStorageError``.

    A storage error's text can hold the object URL and key (botocore's
    does), so it is dropped (``from None``) and only its class is
    logged. Celery's soft time limit passes through.

    On its own it is for tidying up after an upload that failed. The upload's
    own calls are counted already, and a storage that refuses uploads may
    still answer a delete, which would count as a success and hide the failure.
    """
    try:
        return call(*args, **kwargs)
    except (FileNotFoundError, PictureStorageError, SoftTimeLimitExceeded):
        raise
    except Exception as error:
        logger.warning("A picture storage call failed (%s).", type(error).__name__)
        raise PictureStorageError from None


def save_objects(key: str, images: dict[int, bytes]) -> None:
    """Store each size of a new picture under ``key``.

    Raises ``PictureStorageError`` (fixed text) when the storage fails.
    """
    storage = picture_storage()
    for size, data in images.items():
        name = object_name(key, size)
        saved = _storage_call(storage.save, name, ContentFile(data))
        if saved != name:
            # A random key never repeats; if it ever did, the storage
            # chose another name and the stored key would be wrong.
            _cleanup_call(storage.delete, saved)
            raise PictureStorageError


def delete_objects(key: str, *, counted: bool = True) -> None:
    """Delete every size of the picture with ``key``. Missing is fine.

    ``counted`` is False for the cleanup of a failed upload.

    Raises ``PictureStorageError`` (fixed text) when the storage fails.
    """
    storage = picture_storage()
    run = _storage_call if counted else _cleanup_call
    for size in SIZES:
        name = object_name(key, size)
        try:
            run(storage.delete, name)
        except FileNotFoundError:
            continue


def read_object(key: str, size: int) -> bytes:
    """The stored bytes of one size of the picture with ``key``.

    Raises ``FileNotFoundError`` for a missing object and
    ``PictureStorageError`` (fixed text) when the storage fails.
    """
    name = object_name(key, size)

    def read() -> bytes:
        with picture_storage().open(name, "rb") as stored:
            data: bytes = stored.read()
        return data

    return _storage_call(read)


# Who may upload and see.

UPLOAD_NOT_ALLOWED_MESSAGE: Final = (
    "You can't upload a profile picture. Pictures are available from age 18."
)
UPLOAD_BLOCKED_MESSAGE: Final = "You can't upload a profile picture."


class UploadNotAllowed(PermissionError):
    """The player may not upload: 13 to 17, no birth data, or blocked."""


class PictureChanged(ValueError):
    """The reported player has no picture any more."""

    def __init__(self) -> None:
        super().__init__("The reported picture was already removed.")


class ReportClosed(ValueError):
    """The report was already closed: it removes nothing."""

    def __init__(self) -> None:
        super().__init__("The report is already closed.")


class NotAllowedToRemove(PermissionError):
    """The actor may not remove pictures as a moderator."""

    def __init__(self) -> None:
        super().__init__("Only a moderator can remove a player's picture.")


def upload_refusal(player: Player) -> str | None:
    """The fixed refusal for an upload by ``player`` now, or None.

    Judged at the time of the call, so the app never judges an age.
    """
    if player.picture_upload_blocked:
        return UPLOAD_BLOCKED_MESSAGE
    if is_name_format_locked(player):
        # 13 to 17 on the age limit date, or no birth year and month.
        return UPLOAD_NOT_ALLOWED_MESSAGE
    return None


def may_upload(player: Player) -> bool:
    """Whether ``player`` may upload a picture now."""
    return upload_refusal(player) is None


def picture_shown_to(player: Player, viewer: "_User | AnonymousUser | None") -> bool:
    """Whether ``viewer`` may see ``player``'s picture.

    Load ``player`` with its ``privacy`` and ``account``. False when
    there is no picture, and when ``picture_visibility`` hides it (which
    also needs the player's Account active for any other viewer). A hidden
    picture and none look alike.
    """
    if not player.picture_version:
        return False
    return bool(player.privacy.visible_to("picture_visibility", viewer))


def picture_url(player: Player, size: int) -> str:
    """The app route that serves one size of ``player``'s picture."""
    return (
        f"/api/v1/players/{player.public_code}/picture/{player.picture_version}/{size}"
    )


# Changes.

RULE_MODERATOR_REMOVED: Final = "moderator_removed"
RULE_MODERATOR_BLOCKED: Final = "moderator_blocked"


def new_token() -> str:
    """A new random picture key or version."""
    return secrets.token_hex(16)


@contextmanager
def new_picture(images: dict[int, bytes]) -> Iterator[str]:
    """Store ``images`` under a new key, then run the body in a transaction.

    Yields the key, for the body to write on the row that names it. When
    the transaction does not commit, the objects are deleted again.
    """
    key = new_token()
    # Set by the first hook after the commit: from then on a row names the
    # new objects, so a later error must not delete them.
    committed: list[bool] = []
    try:
        save_objects(key, images)
        with transaction.atomic():
            transaction.on_commit(lambda: committed.append(True))
            yield key
    except BaseException:
        if not committed:
            _discard(key)
        raise


def set_picture(
    *, player: Player, actor: "_User | AnonymousUser | None", file: IO[bytes]
) -> Player:
    """Set ``player``'s picture from ``file``, as the player.

    Raises ``NotOwnPlayer`` unless ``actor`` is the Player's own active
    Account, ``UploadNotAllowed`` (fixed text) for a player aged 13 to 17,
    with no birth year and month, or blocked by a moderator, and
    ``PictureRefused`` for a file that is not an accepted picture. Each
    check comes before anything is stored. Replaces any earlier picture,
    whose objects are deleted after commit.
    """
    refuse_unless_owner(player, actor)
    refusal = upload_refusal(player)
    if refusal is not None:
        raise UploadNotAllowed(refusal)
    with new_picture(process_upload(file)) as key:
        locked = _hold_and_lock(player, actor)
        refusal = upload_refusal(locked)
        if refusal is not None:
            raise UploadNotAllowed(refusal)
        old_key = locked.picture_key
        locked.picture_key = key
        locked.picture_version = new_token()
        locked.save(update_fields=["picture_key", "picture_version"])
        if old_key:
            queue_deletion(old_key)
        # Open Picture Reports stay open: a replace never dodges one.
        # The field name only: never the key, version, or URL.
        record_event(
            action=AuditAction.PLAYER_PICTURE_SET,
            target=locked,
            actor=actor,
            after={"fields": ["picture"], "replaced": bool(old_key)},
        )
    player.picture_key = locked.picture_key
    player.picture_version = locked.picture_version
    return player


def remove_picture(*, player: Player, actor: "_User | AnonymousUser | None") -> bool:
    """Remove ``player``'s picture, as the player. True when one was removed.

    Raises ``NotOwnPlayer`` unless ``actor`` is the Player's own active
    Account. No picture: nothing written, False.
    """
    refuse_unless_owner(player, actor)
    with transaction.atomic():
        locked = _hold_and_lock(player, actor)
        if not locked.picture_key:
            return False
        _clear(locked)
        # Open Picture Reports stay open: removing the picture and
        # uploading another never dodges one (ADR 0107).
        record_event(
            action=AuditAction.PLAYER_PICTURE_REMOVE,
            target=locked,
            actor=actor,
            after={"fields": ["picture"], "by": "player"},
        )
    player.picture_key = ""
    player.picture_version = ""
    return True


def may_moderate(actor: "_User | AnonymousUser | None") -> bool:
    """Whether ``actor`` may remove pictures and close Picture Reports.

    Reads the Account again, so a revoked permission or a deactivation
    already committed counts.
    """
    if actor is None or not actor.is_authenticated or actor.pk is None:
        return False
    from django.contrib.auth import get_user_model

    fresh = get_user_model().objects.filter(pk=actor.pk, is_active=True).first()
    return bool(fresh is not None and fresh.has_perm(REMOVE_PERMISSION))


REMOVE_PERMISSION: Final = "players.remove_picture"


def moderator_remove_picture(
    *,
    report: PictureReport,
    moderator: "_User | AnonymousUser",
    block_uploads: bool = False,
) -> bool:
    """Remove the current picture of the player ``report`` is on, as a
    moderator, and optionally block further uploads.

    Needs an active Account with ``players.remove_picture`` (else
    ``NotAllowedToRemove``) and an open report (else ``ReportClosed``,
    or ``PictureReport.DoesNotExist`` when the report or its Player was
    deleted meanwhile).
    The current picture goes, whatever its version: a replace, or a
    removal and a new upload, never dodges an open report (ADR 0107).
    Clears the picture, optionally blocks further uploads, closes every
    open report on the player, records one ``player.picture_remove``
    event naming the report, and emails the player once after commit.

    When the player has no picture now, ``block_uploads`` still blocks
    and closes the open reports, recording one ``player.picture_block``
    event and sending no email (nothing was removed); without it,
    ``PictureChanged``. True when a picture was removed.
    """
    if not may_moderate(moderator) or moderator.pk is None:
        raise NotAllowedToRemove
    with transaction.atomic():
        if not hold_active_account(moderator.pk):
            raise NotAllowedToRemove
        locked = (
            Player.objects.select_for_update(of=("self",))
            .filter(pk=report.player_id)
            .first()
        )
        if locked is None:
            # The Player was deleted meanwhile, and its reports with it.
            raise PictureReport.DoesNotExist
        stored = PictureReport.objects.select_for_update().get(pk=report.pk)
        if stored.closed_at is not None:
            raise ReportClosed
        removed = bool(locked.picture_key)
        if not removed and not block_uploads:
            raise PictureChanged
        if removed:
            _clear(locked)
        if block_uploads and not locked.picture_upload_blocked:
            locked.picture_upload_blocked = True
            locked.save(update_fields=["picture_upload_blocked"])
        close_open_reports(
            locked,
            actor=moderator,
            rule=RULE_MODERATOR_REMOVED if removed else RULE_MODERATOR_BLOCKED,
        )
        # The report's row id under an *_id key, which the data export
        # leaves out; never the key, version, or URL.
        if removed:
            record_event(
                action=AuditAction.PLAYER_PICTURE_REMOVE,
                target=locked,
                actor=moderator,
                after={
                    "fields": ["picture"],
                    "by": "moderator",
                    "report_id": stored.pk,
                    "upload_blocked": locked.picture_upload_blocked,
                },
            )
        else:
            record_event(
                action=AuditAction.PLAYER_PICTURE_BLOCK,
                target=locked,
                actor=moderator,
                after={
                    "fields": ["picture_upload_blocked"],
                    "report_id": stored.pk,
                    "upload_blocked": True,
                },
            )
            return False
        player_id = locked.pk

        def email() -> None:
            from apps.players.emails import send_picture_removed_email

            send_picture_removed_email(player_id)

        transaction.on_commit(email)
    return True


def clear_for_removal(player: Player) -> list[str]:
    """Clear ``player``'s picture fields for Account deletion (#116).

    Call inside the deletion's transaction, with the Player locked.
    Queues every stored object for deletion after commit and returns the
    cleared field names (``picture``, or none when there was no picture).
    Records nothing of its own: the deletion's event covers it. A kept
    Player keeps ``picture_upload_blocked``: a moderator's block is a
    moderation record, not personal data.
    """
    cleared: list[str] = []
    if player.picture_key:
        _clear(player)
        cleared.append("picture")
    elif player.picture_version:
        player.picture_version = ""
        player.save(update_fields=["picture_version"])
    return cleared


def _hold_and_lock(player: Player, actor: "_User | AnonymousUser | None") -> Player:
    if actor is None or actor.pk is None or not hold_active_account(actor.pk):
        raise NotOwnPlayer("Only the player can change their own Player.")
    return lock_own_player(player, actor)


def _clear(locked: Player) -> None:
    """Clear the picture of the locked Player and queue its objects."""
    key = locked.picture_key
    locked.picture_key = ""
    locked.picture_version = ""
    locked.save(update_fields=["picture_key", "picture_version"])
    if key:
        queue_deletion(key)


def queue_deletion(key: str) -> None:
    """Record ``key`` for deletion and run the task after commit."""
    PictureDeletion.objects.get_or_create(key=key)
    transaction.on_commit(_start_deletion)


def _start_deletion() -> None:
    from apps.players.tasks import delete_removed_pictures

    try:
        delete_removed_pictures.delay()
    except Exception as error:
        # The broker is down: the daily sweep deletes the objects.
        logger.warning(
            "Could not queue the picture deletion task (%s).", type(error).__name__
        )


def _discard(key: str) -> None:
    """Delete the objects of an upload whose transaction failed."""
    try:
        delete_objects(key, counted=False)
    except Exception as error:
        # The sweep deletes them after a day.
        logger.warning(
            "Could not delete a failed upload's objects (%s).", type(error).__name__
        )


def close_open_reports(
    player: Player,
    *,
    actor: "_User | AnonymousUser | None",
    rule: str,
    reason: str = "",
) -> int:
    """Close every open Picture Report on ``player``; how many.

    Call inside the transaction that holds the Player's lock. One
    ``picture_report.close`` event each, naming ``rule``. Pass the
    moderator as ``actor`` only for a moderator's removal or block; every
    other close (Account deletion, the under-13 removal) passes None, so
    the event reaches no one's data export. The player's own removal
    closes nothing.
    """
    from apps.players.picture_reports import close_locked

    reports = PictureReport.objects.select_for_update().filter(
        player_id=player.pk, closed_at__isnull=True
    )
    count = 0
    for report in reports.order_by("pk"):
        close_locked(report, actor=actor, rule=rule, reason=reason)
        count += 1
    return count


# Deleting removed objects.

SWEEP_AFTER: Final = timedelta(days=1)


def delete_removed() -> int:
    """Delete the objects of every queued ``PictureDeletion``; how many.

    Each row goes once its objects are gone (a missing object counts as
    gone). A row whose delete fails stays, with ``attempts`` raised, and
    after the loop ``PictureStorageError`` is raised so the task retries
    with backoff. Celery's soft time limit is never caught. Safe to run
    twice. Logs counts and error classes only.
    """
    deleted = 0
    failed = 0
    for row_id in PictureDeletion.objects.order_by("pk").values_list("pk", flat=True):
        with transaction.atomic():
            row = (
                PictureDeletion.objects.select_for_update(skip_locked=True)
                .filter(pk=row_id)
                .first()
            )
            if row is None:
                continue
            try:
                delete_objects(row.key)
            except SoftTimeLimitExceeded:
                raise
            except Exception as error:
                row.attempts += 1
                row.save(update_fields=["attempts"])
                failed += 1
                logger.warning(
                    "Could not delete a removed picture (%s).", type(error).__name__
                )
                continue
            row.delete()
            deleted += 1
    if deleted:
        logger.info("Deleted %s removed pictures.", deleted)
    if failed:
        raise PictureStorageError
    return deleted


def sweep_unnamed(now: datetime | None = None) -> int:
    """Delete stored pictures that no Player and no Club names, older than
    ``SWEEP_AFTER``.

    Catches objects a failed upload or a lost deletion left behind. An
    upload writes its objects before the transaction that names them, so
    a young object is never touched. Returns how many keys it deleted.

    With no bucket and DEBUG off (``UnavailableStorage``) nothing can be
    stored, so with no ``PictureDeletion`` row waiting it returns 0
    without a storage call. With a row waiting, a face may be stranded
    in a bucket that is no longer set, so it raises
    ``PictureStorageError`` as any storage failure does.
    """
    from apps.players.storage import UnavailableStorage

    storage = picture_storage()
    if isinstance(storage, UnavailableStorage) and not PictureDeletion.objects.exists():
        return 0
    cutoff = (now or timezone.now()) - SWEEP_AFTER
    try:
        keys, _files = _storage_call(storage.listdir, PREFIX)
    except FileNotFoundError:
        return 0
    candidates = [key for key in keys if is_key(key)]
    # Every model that names a stored picture, taken-down Clubs included. One
    # left out would lose its live pictures here.
    named = {
        key
        for rows in (Player.objects, Club.objects)
        for key in rows.filter(picture_key__in=candidates).values_list(
            "picture_key", flat=True
        )
    }
    deleted = 0
    for key in candidates:
        # A named key costs no request.
        if key in named:
            continue
        try:
            newest = _newest(storage, key)
            if newest is None or newest > cutoff:
                continue
            delete_objects(key)
        except SoftTimeLimitExceeded:
            raise
        except Exception as error:
            # One key's failure; the next run tries it again. The class
            # only: a storage error's text can hold the key.
            logger.warning(
                "Could not sweep a stored picture (%s).", type(error).__name__
            )
            continue
        deleted += 1
    if deleted:
        logger.info("Swept %s unnamed pictures.", deleted)
    return deleted


def _newest(storage: Storage, key: str) -> datetime | None:
    """The newest modified time of the objects under ``key``, or None.

    A size that is gone is skipped, whatever the storage raises for it
    (S3 raises its own error, not ``FileNotFoundError``). When no size
    gives a time, the last error other than ``FileNotFoundError`` is
    raised again; with none, the folder is empty and None comes back.
    Celery's ``SoftTimeLimitExceeded`` is raised at once, so the sweep
    stops at its time limit.
    """
    times = []
    failure: Exception | None = None
    for size in SIZES:
        try:
            name = object_name(key, size)
            times.append(_counted_call(storage.get_modified_time, name))
        except FileNotFoundError:
            continue
        except SoftTimeLimitExceeded:
            raise
        except Exception as error:
            failure = error
    if not times and failure is not None:
        raise failure
    return max(times, default=None)
