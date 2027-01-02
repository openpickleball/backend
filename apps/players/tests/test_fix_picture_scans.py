"""The work one uploaded picture can cause is limited (GHSA-8f63-6h8f-428w).

A progressive JPEG can hold thousands of scans of a few bytes each, and
each costs a pass over the whole picture, so a small file within the byte
and pixel caps could keep a web worker busy past gunicorn's timeout. Pillow
makes every image."""

import io
import time

import pytest
from PIL import Image, ImageFile

from apps.players import pictures
from apps.players.pictures import (
    MAX_JPEG_SCANS,
    NOT_A_PICTURE_MESSAGE,
    SIZES,
    PictureRefused,
    process_upload,
)
from apps.players.tests.picture_support import jpeg_bytes, many_scans_jpeg


def _jpeg(mode: str, **params: object) -> bytes:
    buffer = io.BytesIO()
    Image.effect_noise((900, 700), 60).convert(mode).save(buffer, "JPEG", **params)
    return buffer.getvalue()


def _accepted(data: bytes) -> None:
    assert set(process_upload(io.BytesIO(data))) == set(SIZES)


def _refused(data: bytes) -> None:
    with pytest.raises(PictureRefused) as caught:
        process_upload(io.BytesIO(data))
    assert str(caught.value) == NOT_A_PICTURE_MESSAGE


def _no_load(monkeypatch: pytest.MonkeyPatch) -> None:
    def load(image: ImageFile.ImageFile) -> None:
        pytest.fail("The pixels were loaded.")

    monkeypatch.setattr(ImageFile.ImageFile, "load", load)


def test_a_small_jpeg_with_many_scans_is_refused_before_it_decodes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_load(monkeypatch)
    data = many_scans_jpeg(20_000, (5000, 5000))
    assert len(data) < 1024 * 1024

    _refused(data)


def test_the_scan_limit_is_exact() -> None:
    _accepted(many_scans_jpeg(MAX_JPEG_SCANS))
    _refused(many_scans_jpeg(MAX_JPEG_SCANS + 1))


@pytest.mark.parametrize("mode", ["L", "RGB", "CMYK"])
@pytest.mark.parametrize("progressive", [False, True])
def test_a_normal_jpeg_is_accepted(mode: str, progressive: bool) -> None:
    _accepted(_jpeg(mode, progressive=progressive))


def test_restart_markers_are_not_scans() -> None:
    data = _jpeg("RGB", progressive=True, restart_marker_blocks=1)
    assert data.count(b"\xff\xd0") > MAX_JPEG_SCANS

    _accepted(data)


def test_scan_bytes_outside_the_photo_do_not_count() -> None:
    # A comment before the photo, and what a phone puts after it (a short
    # video or a second picture): neither is decoded.
    fake = b"\xff\xda" * (MAX_JPEG_SCANS + 1)

    _accepted(_jpeg("RGB", comment=fake))
    _accepted(jpeg_bytes() + fake)


@pytest.mark.parametrize(
    "hidden",
    [
        pytest.param(b"\xff" * 9, id="fill bytes"),
        pytest.param(b"\x12\x34\xff\x00\xff\xd3", id="data, stuffing, restart"),
        pytest.param(b"\xff\xfe\x00\x00", id="comment with a length of 0"),
        pytest.param(b"\xff\xfe\x00\x04ab", id="comment"),
    ],
)
def test_scans_cannot_be_hidden_from_the_count(hidden: bytes) -> None:
    # Each is something the decoder steps over to reach the next scan.
    data = many_scans_jpeg(MAX_JPEG_SCANS + 1)

    _refused(data.replace(b"\xff\xda", hidden + b"\xff\xda"))


def test_an_mpo_first_frame_with_many_scans_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    buffer = io.BytesIO()
    frame = Image.new("L", (300, 300), 128)
    frame.save(buffer, "MPO", save_all=True, append_images=[frame])
    data = buffer.getvalue()
    scan = b"\xff\xda\x00\x08\x01\x01\x00\x01\x3f\x00"
    end = data.index(b"\xff\xd9")
    data = data[:end] + scan * MAX_JPEG_SCANS + data[end:]
    with Image.open(io.BytesIO(data)) as opened:
        assert opened.format == "MPO"
    _no_load(monkeypatch)

    _refused(data)


def test_counting_a_hostile_file_is_quick() -> None:
    head = jpeg_bytes()[:-2]
    for filler in (b"\xff", b"\xff\x00", b"\xff\xd0", b"\xff\xfe\x00\x02"):
        data = head + filler * (4 * 1024 * 1024 // len(filler))
        start = time.process_time()
        pictures._jpeg_scans(data)
        assert time.process_time() - start < 5


@pytest.mark.parametrize("fmt", ["JPEG", "PNG"])
def test_a_decode_past_its_time_is_refused(
    monkeypatch: pytest.MonkeyPatch, fmt: str
) -> None:
    buffer = io.BytesIO()
    Image.effect_noise((900, 900), 60).save(buffer, fmt)
    data = buffer.getvalue()
    _accepted(data)
    # The header reads in time, and the time is up when the pixels load.
    now = time.monotonic()
    clock = [now]
    monkeypatch.setattr(pictures, "_clock", lambda: clock[0])
    draft = pictures._draft

    def slow_draft(image: Image.Image) -> None:
        draft(image)
        clock[0] = now + pictures.MAX_DECODE_SECONDS + 1

    monkeypatch.setattr(pictures, "_draft", slow_draft)

    _refused(data)
