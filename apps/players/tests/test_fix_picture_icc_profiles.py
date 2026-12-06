"""An upload whose ICC profile does not fit its pixels is never a 500
(#169 review). Pillow makes every image; no real photo."""

import io
from typing import Literal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image, ImageCms

from apps.players.pictures import SIZES, PictureRefused, process_upload

type ProfileName = Literal["LAB", "XYZ", "sRGB"]


def _profile(name: ProfileName) -> bytes:
    return bytes(ImageCms.ImageCmsProfile(ImageCms.createProfile(name)).tobytes())


def _jpeg(mode: str, color: tuple[int, ...], profile: bytes) -> SimpleUploadedFile:
    buffer = io.BytesIO()
    Image.new(mode, (300, 200), color).save(buffer, "JPEG", icc_profile=profile)
    return SimpleUploadedFile("a.jpg", buffer.getvalue(), "image/jpeg")


@pytest.mark.parametrize(
    ("mode", "color", "profile"),
    [
        ("RGB", (200, 50, 50), "LAB"),
        ("RGB", (200, 50, 50), "XYZ"),
        ("CMYK", (0, 100, 100, 0), "sRGB"),
    ],
)
def test_a_profile_that_does_not_fit_is_stored_or_refused_never_a_500(
    mode: str, color: tuple[int, ...], profile: ProfileName
) -> None:
    upload = _jpeg(mode, color, _profile(profile))

    try:
        stored = process_upload(upload)
    except PictureRefused:
        return
    assert set(stored) == set(SIZES)


def test_garbage_profile_bytes_are_not_a_500() -> None:
    upload = _jpeg("RGB", (1, 2, 3), b"not an icc profile at all" * 8)

    try:
        stored = process_upload(upload)
    except PictureRefused:
        return
    assert set(stored) == set(SIZES)
