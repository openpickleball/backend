"""A phone photo saved as MPO (a JPEG with a second image, such as a gain
map or depth map) is accepted from its first frame (#169 review).
Animated pictures stay refused. Pillow makes every image."""

import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.players.pictures import SIZES, PictureRefused, process_upload


def _mpo() -> bytes:
    first = Image.new("RGB", (300, 200), (200, 30, 30))
    second = Image.new("RGB", (150, 100), (10, 10, 240))
    buffer = io.BytesIO()
    first.save(buffer, "MPO", save_all=True, append_images=[second])
    return buffer.getvalue()


def test_an_mpo_is_stored_from_its_first_frame() -> None:
    data = _mpo()
    with Image.open(io.BytesIO(data)) as opened:
        assert opened.format == "MPO"
        assert getattr(opened, "n_frames", 1) == 2

    stored = process_upload(SimpleUploadedFile("a.jpg", data, "image/jpeg"))

    assert set(stored) == set(SIZES)
    with Image.open(io.BytesIO(stored[128])) as small:
        pixel = small.convert("RGB").getpixel((64, 64))
    assert isinstance(pixel, tuple)
    red, _green, blue = pixel
    assert red > 150
    assert blue < 100


def _animated(fmt: str) -> bytes:
    frames = [Image.new("RGB", (40, 40), color) for color in ("red", "blue")]
    buffer = io.BytesIO()
    frames[0].save(buffer, fmt, save_all=True, append_images=frames[1:])
    return buffer.getvalue()


@pytest.mark.parametrize("fmt", ["PNG", "WEBP", "GIF"])
def test_an_animated_picture_is_still_refused(fmt: str) -> None:
    upload = SimpleUploadedFile("a", _animated(fmt), "application/octet-stream")

    with pytest.raises(PictureRefused):
        process_upload(upload)
