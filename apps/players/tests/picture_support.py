"""Shared helpers for the profile picture tests (#169). Pillow makes every
image here: no real photo."""

import io

import pytest
from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from pytest_django.fixtures import Settings

from apps.players import pictures


def jpeg_bytes(color: str = "red", size: tuple[int, int] = (300, 300)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "JPEG")
    return buffer.getvalue()


def jpeg_upload(color: str = "red") -> SimpleUploadedFile:
    return SimpleUploadedFile("picture.jpg", jpeg_bytes(color), "image/jpeg")


@pytest.fixture
def picture_storage(monkeypatch: pytest.MonkeyPatch) -> InMemoryStorage:
    """A new, empty in-memory picture storage for one test."""
    fresh = InMemoryStorage()
    monkeypatch.setattr(pictures, "picture_storage", lambda: fresh)
    return fresh


@pytest.fixture
def pictures_on(
    settings: Settings, picture_storage: InMemoryStorage
) -> InMemoryStorage:
    """Profile pictures on, with a fresh storage."""
    settings.PROFILE_PICTURES_ENABLED = True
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
