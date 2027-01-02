"""Shared helpers for the profile picture tests (#169). Pillow makes every
image here: no real photo."""

import io

import pytest
from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.players import pictures


def jpeg_bytes(color: str = "red", size: tuple[int, int] = (300, 300)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "JPEG")
    return buffer.getvalue()


def jpeg_upload(color: str = "red") -> SimpleUploadedFile:
    return SimpleUploadedFile("picture.jpg", jpeg_bytes(color), "image/jpeg")


def many_scans_jpeg(scans: int, size: tuple[int, int] = (300, 300)) -> bytes:
    """A grey progressive JPEG of exactly ``scans`` scans (6 at least): a
    real one, then scans of ten bytes each that hold no data."""
    buffer = io.BytesIO()
    Image.new("L", size, 128).save(buffer, "JPEG", progressive=True)
    data = buffer.getvalue()
    # Entropy-coded data never holds these two bytes, and Pillow writes no
    # thumbnail here, so each is a scan.
    empty = b"\xff\xda\x00\x08\x01\x01\x00\x01\x3f\x00"
    return data[:-2] + empty * (scans - data.count(b"\xff\xda")) + data[-2:]


@pytest.fixture
def picture_storage(monkeypatch: pytest.MonkeyPatch) -> InMemoryStorage:
    """A new, empty in-memory picture storage for one test."""
    fresh = InMemoryStorage()
    monkeypatch.setattr(pictures, "picture_storage", lambda: fresh)
    return fresh


@pytest.fixture
def pictures_on(picture_storage: InMemoryStorage) -> InMemoryStorage:
    """A new, empty picture storage, as the profile picture tests name it."""
    return picture_storage


def stored_names(storage: InMemoryStorage) -> set[str]:
    """Every stored object name under ``pictures/``."""
    names: set[str] = set()
    try:
        keys, _ = storage.listdir("pictures")
    except FileNotFoundError:
        return names
    for key in keys:
        _, files = storage.listdir(f"pictures/{key}")
        names.update(f"pictures/{key}/{name}" for name in files)
    return names
