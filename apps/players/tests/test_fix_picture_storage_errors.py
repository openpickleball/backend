"""A storage error never reveals an object's key (#169 review).

botocore's error text holds the object URL, key included. Every picture
storage call turns any error other than a missing object into one fixed
text, logs the error class only, and each caller answers without the key:
the picture route and the admin view refuse, the upload refuses and
discards, and the export leaves the picture out. Made-up data only;
Pillow makes every image."""

import logging
from typing import Any

import pytest
from django.contrib.auth.models import Group
from django.core.files.base import File
from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.exports.builder import build_export
from apps.matches.permissions import MODERATOR_GROUP
from apps.players import pictures
from apps.players.models import PictureReportReason, Player
from apps.players.picture_reports import report_picture
from apps.players.pictures import picture_url, set_picture
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import jpeg_bytes, jpeg_upload

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("commit_after_each_request"),
]

LEAK = "https://made-up-bucket.example"


class _Breakable(InMemoryStorage):
    """Fails every call once ``broken`` is set, as S3 does, with the
    object's URL in the error text."""

    broken = False

    def _fail(self, name: str) -> None:
        if self.broken:
            raise RuntimeError(f"An error occurred for {LEAK}/{name}")

    def _save(self, name: str, content: File[Any]) -> str:
        self._fail(name)
        return str(super()._save(name, content))  # type: ignore[misc]

    def _open(self, name: str, mode: str = "rb") -> File[Any]:
        self._fail(name)
        opened: File[Any] = super()._open(name, mode)  # type: ignore[misc]
        return opened

    def delete(self, name: str) -> None:
        self._fail(name)
        super().delete(name)

    def listdir(self, path: str) -> tuple[list[str], list[str]]:
        self._fail(path)
        listed: tuple[list[str], list[str]] = super().listdir(path)
        return listed


@pytest.fixture
def storage(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> _Breakable:
    settings.PROFILE_PICTURES_ENABLED = True
    fresh = _Breakable()
    monkeypatch.setattr(pictures, "picture_storage", lambda: fresh)
    return fresh


def _with_picture() -> Player:
    player = PlayerFactory.create()
    return set_picture(player=player, actor=player.account, file=jpeg_upload())


def _client(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _no_leak(text: str, player: Player | None = None) -> None:
    assert LEAK not in text
    if player is not None and player.picture_key:
        assert player.picture_key not in text


def test_each_storage_helper_raises_the_fixed_error(
    storage: _Breakable, caplog: Any
) -> None:
    player = _with_picture()
    storage.broken = True

    with caplog.at_level(logging.DEBUG):
        for call in (
            lambda: pictures.read_object(player.picture_key, 512),
            lambda: pictures.delete_objects(player.picture_key),
            lambda: pictures.save_objects("a" * 32, {128: b"x", 512: b"y"}),
        ):
            with pytest.raises(pictures.PictureStorageError) as raised:
                call()
            _no_leak(str(raised.value), player)
            assert raised.value.__cause__ is None
            assert raised.value.__suppress_context__

    _no_leak(caplog.text, player)
    assert "RuntimeError" in caplog.text


def test_the_picture_route_refuses_without_the_key(
    storage: _Breakable, caplog: Any
) -> None:
    player = _with_picture()
    client = _client(player.account)
    storage.broken = True

    with caplog.at_level(logging.DEBUG):
        response = client.get(picture_url(player, 512))

    assert response.status_code in {404, 503}
    _no_leak(response.content.decode(), player)
    _no_leak(caplog.text, player)


def test_the_upload_refuses_without_the_key(storage: _Breakable, caplog: Any) -> None:
    player = PlayerFactory.create()
    client = _client(player.account)
    storage.broken = True

    with caplog.at_level(logging.DEBUG):
        response = client.post(
            "/api/v1/me/player/picture",
            {"file": SimpleUploadedFile("a.jpg", jpeg_bytes())},
        )

    assert response.status_code == 503
    _no_leak(response.content.decode())
    _no_leak(caplog.text)
    player.refresh_from_db()
    assert player.picture_key == ""


def test_the_export_leaves_the_picture_out(storage: _Breakable, caplog: Any) -> None:
    player = _with_picture()
    storage.broken = True

    with caplog.at_level(logging.DEBUG):
        export = build_export(player.account)

    assert export.profile_picture is None
    _no_leak(caplog.text, player)


def test_the_admin_view_refuses_without_the_key(
    storage: _Breakable, caplog: Any
) -> None:
    player = _with_picture()
    reporter = PlayerFactory.create()
    report = report_picture(
        player.pk, actor=reporter.account, reason=PictureReportReason.OTHER
    )
    moderator: User = UserFactory.create(is_staff=True)
    moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    client = _client(moderator)
    storage.broken = True

    with caplog.at_level(logging.DEBUG):
        response = client.get(
            reverse("admin:players_picturereport_picture", args=[report.pk])
        )

    assert response.status_code in {404, 503}
    _no_leak(response.content.decode(), player)
    _no_leak(caplog.text, player)
