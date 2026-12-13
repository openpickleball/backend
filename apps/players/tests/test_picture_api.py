"""The profile picture operations (#169, ADR 0107). Made-up data only;
Pillow makes every image."""

import io
from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from PIL import Image
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.players.models import PictureReport, Player, Visibility
from apps.players.pictures import (
    NOT_A_PICTURE_MESSAGE,
    PICTURE_TOO_LARGE_MESSAGE,
    UPLOAD_BLOCKED_MESSAGE,
    UPLOAD_DISABLED_MESSAGE,
    UPLOAD_NOT_ALLOWED_MESSAGE,
)
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import (
    jpeg_bytes,
    picture_storage,
    pictures_on,
    stored_names,
)
from apps.players.upload_limits import MAX_REQUEST_BYTES
from config.throttling import FixedWindowThrottle

__all__ = ["picture_storage", "pictures_on"]

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("commit_after_each_request"),
]

UPLOAD = "/api/v1/me/player/picture"
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}


@pytest.fixture(autouse=True)
def _pinned_throttles(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    cache.clear()
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: 1.8e9))
    yield
    cache.clear()


def _client(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _upload(client: Client, data: bytes | None = None, name: str = "a.jpg") -> Any:
    file = SimpleUploadedFile(name, jpeg_bytes() if data is None else data)
    return client.post(UPLOAD, {"file": file})


def _with_picture(player: Player | None = None) -> tuple[Player, Client]:
    player = player or PlayerFactory.create()
    client = _client(player.account)
    response = _upload(client)
    assert response.status_code == 200, response.content
    player.refresh_from_db()
    return player, client


def _gps_jpeg() -> bytes:
    exif = Image.Exif()
    gps = exif.get_ifd(0x8825)
    gps[1] = "N"
    gps[2] = (12.0, 34.0, 56.0)
    buffer = io.BytesIO()
    Image.new("RGB", (400, 400), "green").save(buffer, "JPEG", exif=exif)
    return buffer.getvalue()


# Upload.


def test_upload_returns_the_own_player_with_the_picture(
    pictures_on: InMemoryStorage,
) -> None:
    player = PlayerFactory.create()

    response = _upload(_client(player.account), _gps_jpeg())

    assert response.status_code == 200
    body = response.json()
    player.refresh_from_db()
    base = f"/api/v1/players/{player.public_code}/picture/{player.picture_version}"
    assert body["picture"] == {"small": f"{base}/128", "large": f"{base}/512"}
    assert body["picture_upload_allowed"] is True
    assert player.picture_key not in response.content.decode()


def test_the_served_picture_has_no_exif(pictures_on: InMemoryStorage) -> None:
    player = PlayerFactory.create()
    client = _client(player.account)
    body = _upload(client, _gps_jpeg()).json()

    response = client.get(body["picture"]["large"])

    assert response.status_code == 200
    assert response["Content-Type"] == "image/webp"
    assert response["Cache-Control"] == "private, no-cache"
    assert response["X-Content-Type-Options"] == "nosniff"
    with Image.open(io.BytesIO(response.content)) as image:
        assert image.size == (512, 512)
        assert not image.getexif()
        assert "exif" not in image.info


def test_a_text_file_is_422(pictures_on: InMemoryStorage) -> None:
    player = PlayerFactory.create()

    response = _upload(_client(player.account), b"plain text, not a picture")

    assert response.status_code == 422
    [error] = response.json()["errors"]
    assert error["message"] == NOT_A_PICTURE_MESSAGE
    assert stored_names(pictures_on) == set()


def test_an_oversized_body_is_413_before_it_is_read(
    pictures_on: InMemoryStorage,
) -> None:
    player = PlayerFactory.create()
    client = _client(player.account)

    response = client.generic(
        "POST",
        UPLOAD,
        b"",
        content_type="multipart/form-data; boundary=x",
        CONTENT_LENGTH=str(MAX_REQUEST_BYTES + 1),
    )

    assert response.status_code == 413
    assert response.json()["message"] == PICTURE_TOO_LARGE_MESSAGE


def test_an_oversized_file_is_413(pictures_on: InMemoryStorage) -> None:
    player = PlayerFactory.create()

    response = _upload(_client(player.account), b"\xff" * (5 * 1024 * 1024 + 1))

    assert response.status_code == 413
    assert stored_names(pictures_on) == set()


def test_upload_is_403_while_the_setting_is_off(
    picture_storage: InMemoryStorage,
) -> None:
    player = PlayerFactory.create()

    response = _upload(_client(player.account))

    assert response.status_code == 403
    assert response.json()["message"] == UPLOAD_DISABLED_MESSAGE


def test_a_minor_gets_403(pictures_on: InMemoryStorage) -> None:
    player = PlayerFactory.create(minor=True)
    client = _client(player.account)

    assert client.get("/api/v1/me/player").json()["picture_upload_allowed"] is False
    response = _upload(client)

    assert response.status_code == 403
    assert response.json()["message"] == UPLOAD_NOT_ALLOWED_MESSAGE


def test_a_blocked_player_gets_403(pictures_on: InMemoryStorage) -> None:
    player = PlayerFactory.create()
    Player.objects.filter(pk=player.pk).update(picture_upload_blocked=True)

    response = _upload(_client(player.account))

    assert response.status_code == 403
    assert response.json()["message"] == UPLOAD_BLOCKED_MESSAGE


def test_upload_without_a_player_is_404(pictures_on: InMemoryStorage) -> None:
    response = _upload(_client(UserFactory.create()))

    assert response.status_code == 404


def test_upload_needs_sign_in(pictures_on: InMemoryStorage) -> None:
    assert _upload(Client()).status_code == 401


def test_uploads_have_their_own_day_limit(
    pictures_on: InMemoryStorage, settings: Settings
) -> None:
    settings.API_PROFILE_PICTURE_THROTTLE_PER_DAY = 1
    player = PlayerFactory.create()
    client = _client(player.account)

    assert _upload(client).status_code == 200
    assert _upload(client).status_code == 429


# Replace and remove.


def test_a_replaced_picture_url_is_404(
    pictures_on: InMemoryStorage, django_capture_on_commit_callbacks: Any
) -> None:
    player, client = _with_picture()
    old = client.get("/api/v1/me/player").json()["picture"]["small"]
    old_key = player.picture_key

    with django_capture_on_commit_callbacks(execute=True):
        new = _upload(client, jpeg_bytes("blue")).json()["picture"]["small"]

    assert client.get(old).status_code == 404
    assert client.get(new).status_code == 200
    assert not any(old_key in name for name in stored_names(pictures_on))


def test_delete_removes_the_picture(
    pictures_on: InMemoryStorage, django_capture_on_commit_callbacks: Any
) -> None:
    _player, client = _with_picture()
    url = client.get("/api/v1/me/player").json()["picture"]["small"]

    with django_capture_on_commit_callbacks(execute=True):
        response = client.delete(UPLOAD)

    assert response.status_code == 204
    assert client.get(url).status_code == 404
    assert client.get("/api/v1/me/player").json()["picture"] is None
    assert stored_names(pictures_on) == set()
    assert client.delete(UPLOAD).status_code == 204


# Who sees it.


def test_another_player_sees_the_picture_on_the_profile(
    pictures_on: InMemoryStorage,
) -> None:
    player, _ = _with_picture()
    other = _client(PlayerFactory.create().account)

    profile = other.get(f"/api/v1/players/{player.public_code}").json()

    assert profile["picture"] is not None
    assert other.get(profile["picture"]["small"]).status_code == 200


def test_a_private_picture_is_404_to_others(pictures_on: InMemoryStorage) -> None:
    player, client = _with_picture()
    url = client.get("/api/v1/me/player").json()["picture"]["small"]
    response = client.patch(
        "/api/v1/me/player",
        {"privacy": {"picture_visibility": "private"}},
        content_type="application/json",
    )
    assert response.json()["privacy"]["picture_visibility"] == "private"
    other = _client(PlayerFactory.create().account)

    assert other.get(f"/api/v1/players/{player.public_code}").json()["picture"] is None
    response = other.get(url)
    assert response.status_code == 404
    assert response.json() == NOT_FOUND
    assert client.get(url).status_code == 200


def test_a_minor_cannot_widen_picture_visibility(pictures_on: InMemoryStorage) -> None:
    player = PlayerFactory.create(minor=True)

    response = _client(player.account).patch(
        "/api/v1/me/player",
        {"privacy": {"picture_visibility": "signed_in"}},
        content_type="application/json",
    )

    assert response.status_code == 422
    player.privacy.refresh_from_db()
    assert player.privacy.picture_visibility == Visibility.PRIVATE


def test_the_setting_off_hides_everything(
    pictures_on: InMemoryStorage, settings: Settings
) -> None:
    player, client = _with_picture()
    url = client.get("/api/v1/me/player").json()["picture"]["small"]
    settings.PROFILE_PICTURES_ENABLED = False
    other = _client(PlayerFactory.create().account)

    me = client.get("/api/v1/me/player").json()
    assert me["picture"] is None
    assert me["picture_upload_allowed"] is False
    assert other.get(f"/api/v1/players/{player.public_code}").json()["picture"] is None
    assert client.get(url).status_code == 404
    assert other.get(url).status_code == 404


def test_the_picture_route_needs_sign_in(pictures_on: InMemoryStorage) -> None:
    _player, client = _with_picture()
    url = client.get("/api/v1/me/player").json()["picture"]["small"]

    assert Client().get(url).status_code == 401


@pytest.mark.parametrize("version", ["0" * 32, "not-a-version", "a"])
def test_a_wrong_version_is_404(pictures_on: InMemoryStorage, version: str) -> None:
    player, client = _with_picture()

    response = client.get(f"/api/v1/players/{player.public_code}/picture/{version}/128")

    assert response.status_code == 404


def test_an_inactive_players_picture_is_404(pictures_on: InMemoryStorage) -> None:
    player, client = _with_picture()
    url = client.get("/api/v1/me/player").json()["picture"]["small"]
    other = _client(PlayerFactory.create().account)
    User.objects.filter(pk=player.account_id).update(is_active=False)

    assert other.get(url).status_code == 404


def test_the_etag_gives_304(pictures_on: InMemoryStorage) -> None:
    _player, client = _with_picture()
    url = client.get("/api/v1/me/player").json()["picture"]["small"]
    first = client.get(url)

    second = client.get(url, HTTP_IF_NONE_MATCH=first["ETag"])

    assert second.status_code == 304
    assert second.content == b""
    assert second["Cache-Control"] == "private, no-cache"


# Reports.


def _report(client: Client, code: str, reason: str = "other") -> Any:
    return client.post(
        f"/api/v1/players/{code}/picture/reports",
        {"reason": reason},
        content_type="application/json",
    )


def test_a_report_is_201(pictures_on: InMemoryStorage) -> None:
    player, _ = _with_picture()
    reporter = PlayerFactory.create().account

    response = _report(_client(reporter), player.public_code)

    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"player", "reason", "created_at"}
    assert body["player"] == player.public_code
    assert reporter.email not in response.content.decode()
    assert PictureReport.objects.get().reporter_id == reporter.pk


def test_a_second_open_report_is_409(pictures_on: InMemoryStorage) -> None:
    player, _ = _with_picture()
    client = _client(PlayerFactory.create().account)
    _report(client, player.public_code)

    response = _report(client, player.public_code)

    assert response.status_code == 409
    assert response.json()["code"] == "picture_report_exists"


def test_reports_on_no_visible_picture_are_404(pictures_on: InMemoryStorage) -> None:
    with_picture, owner = _with_picture()
    without = PlayerFactory.create()
    client = _client(PlayerFactory.create().account)

    assert _report(client, without.public_code).json() == NOT_FOUND
    assert _report(owner, with_picture.public_code).json() == NOT_FOUND
    assert _report(_client(UserFactory.create()), with_picture.public_code).json() == (
        NOT_FOUND
    )


def test_an_unknown_reason_is_422(pictures_on: InMemoryStorage) -> None:
    player, _ = _with_picture()

    response = _report(_client(PlayerFactory.create().account), player.public_code, "x")

    assert response.status_code == 422


def test_reports_are_403_while_the_setting_is_off(
    pictures_on: InMemoryStorage, settings: Settings
) -> None:
    player, _ = _with_picture()
    settings.PROFILE_PICTURES_ENABLED = False

    response = _report(_client(PlayerFactory.create().account), player.public_code)

    assert response.status_code == 403


def test_reports_have_their_own_day_limit(
    pictures_on: InMemoryStorage, settings: Settings
) -> None:
    settings.API_PICTURE_REPORT_THROTTLE_PER_DAY = 1
    first, _ = _with_picture()
    second, _ = _with_picture()
    client = _client(PlayerFactory.create().account)

    assert _report(client, first.public_code).status_code == 201
    assert _report(client, second.public_code).status_code == 429


def _reachable(document: dict[str, Any], node: Any, seen: set[str]) -> Iterator[str]:
    """Every key reachable from ``node``, following $refs once each."""
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref not in seen:
            seen.add(ref)
            target: Any = document
            for part in ref.removeprefix("#/").split("/"):
                target = target[part]
            yield from _reachable(document, target, seen)
        for key, value in node.items():
            yield str(key)
            yield from _reachable(document, value, seen)
    elif isinstance(node, list):
        for item in node:
            yield from _reachable(document, item, seen)


def test_no_partner_operation_documents_a_picture() -> None:
    # Pictures are never shared with a partner (ADR 0107).
    from config.api import api

    document = api.get_openapi_schema()
    partner_paths = [
        operations
        for path, operations in document["paths"].items()
        if path.startswith("/api/v1/partner/")
    ]
    assert partner_paths
    keys = set(_reachable(document, partner_paths, set()))
    assert not {key for key in keys if "picture" in key.lower()}


def test_a_picture_over_the_general_body_limit_is_accepted(
    pictures_on: InMemoryStorage, settings: Settings
) -> None:
    # The route keeps its own 5 MiB limit over the 2.5 MiB one (ADR 0040).
    noise = Image.frombytes("RGB", (1000, 1000), bytes(range(256)) * 11719 + b"\0\0\0")
    buffer = io.BytesIO()
    noise.save(buffer, "PNG", compress_level=0)
    data = buffer.getvalue()
    assert settings.DATA_UPLOAD_MAX_MEMORY_SIZE < len(data) < 5 * 1024 * 1024

    response = _upload(_client(PlayerFactory.create().account), data, "a.png")

    assert response.status_code == 200


def test_an_unknown_picture_size_is_invalid_choice_in_the_path() -> None:
    player = PlayerFactory.create()

    response = _client(player.account).get(
        f"/api/v1/players/{player.public_code}/picture/made-up/999"
    )

    assert response.status_code == 422
    (item,) = response.json()["errors"]
    assert (item["field"], item["code"]) == ("path.size", "invalid_choice")
    assert "999" not in response.content.decode()
