"""The Club picture operations (#885, ADR 0172). Made-up data only; Pillow
makes every image."""

import io
from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpRequest
from django.test import Client, RequestFactory
from django.utils import timezone
from PIL import Image
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.clubs.club_pictures import (
    PICTURE_UPLOAD_BLOCKED_MESSAGE,
    PICTURES_DISABLED_MESSAGE,
)
from apps.clubs.club_self_service import CLUB_TAKEN_DOWN_MESSAGE
from apps.clubs.models import Club, ClubPictureReport
from apps.clubs.tests.factories import ClubFactory
from apps.clubs.tests.picture_support import (
    club_admin,
    club_pictures_on,
    club_with_picture,
    picture_objects,
)
from apps.players import pictures
from apps.players.pictures import (
    NOT_A_PICTURE_MESSAGE,
    PICTURE_TOO_LARGE_MESSAGE,
    STORAGE_FAILED_MESSAGE,
)
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import (
    jpeg_bytes,
    picture_storage,
    stored_names,
)
from apps.players.upload_limits import MAX_REQUEST_BYTES, is_upload
from apps.public_ids.api import PublicCodePath
from apps.public_ids.codes import CodeType
from config.auth import MFA_REQUIRED_MESSAGE
from config.throttling import FixedWindowThrottle

__all__ = ["club_pictures_on", "picture_storage"]

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("commit_after_each_request"),
]

BASE = "/api/v1/clubs"
UNKNOWN = PublicCodePath(CodeType.CLUB).example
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


def _player_client() -> Client:
    return _client(PlayerFactory.create().account)


def _upload(client: Client, code: str, data: bytes | None = None) -> Any:
    file = SimpleUploadedFile("a.jpg", jpeg_bytes() if data is None else data)
    return client.post(f"{BASE}/{code}/picture", {"file": file})


def _report(client: Client, code: str, reason: str = "other") -> Any:
    return client.post(
        f"{BASE}/{code}/picture/reports",
        {"reason": reason},
        content_type="application/json",
    )


def _url(club: Club, size: int = 512) -> str:
    return f"{BASE}/{club.public_code}/picture/{club.picture_version}/{size}"


def _set(club: Club, **values: object) -> None:
    Club.objects.filter(pk=club.pk).update(**values)


# Upload


def test_upload_returns_the_club_with_the_picture(
    club_pictures_on: InMemoryStorage,
) -> None:
    club = ClubFactory.create()

    response = _upload(_client(club_admin(club)), club.public_code)

    assert response.status_code == 200, response.content
    club.refresh_from_db()
    base = f"{BASE}/{club.public_code}/picture/{club.picture_version}"
    assert response.json() == {
        "club": club.public_code,
        "name": club.name,
        "city": club.city,
        "region": club.region,
        "taken_down": False,
        "picture": {"small": f"{base}/128", "large": f"{base}/512"},
    }
    assert club.picture_key not in response.content.decode()


def test_upload_without_mfa_is_403_on_every_code(
    club_pictures_on: InMemoryStorage,
) -> None:
    club = ClubFactory.create()
    client = _client(club_admin(club, mfa=False))

    for code in (club.public_code, UNKNOWN):
        for response in (
            _upload(client, code),
            client.delete(f"{BASE}/{code}/picture"),
        ):
            assert response.status_code == 403
            assert response.json()["code"] == "mfa_required"
            assert response.json()["message"] == MFA_REQUIRED_MESSAGE


def test_nobody_else_uploads_or_removes(club_pictures_on: InMemoryStorage) -> None:
    club = club_with_picture()
    outsider = club_admin(ClubFactory.create())
    client = _client(outsider)

    for blocked, taken_down_at in (
        (False, None),
        (True, None),
        (False, timezone.now()),
    ):
        _set(club, picture_upload_blocked=blocked, taken_down_at=taken_down_at)
        for code in (club.public_code, UNKNOWN):
            for response in (
                _upload(client, code),
                client.delete(f"{BASE}/{code}/picture"),
            ):
                assert response.status_code == 404
                assert response.json() == NOT_FOUND
    assert stored_names(club_pictures_on) == picture_objects(club)


def test_every_operation_needs_sign_in(club_pictures_on: InMemoryStorage) -> None:
    club = club_with_picture()
    client = Client()

    assert _upload(client, club.public_code).status_code == 401
    assert client.delete(f"{BASE}/{club.public_code}/picture").status_code == 401
    assert client.get(_url(club)).status_code == 401
    assert _report(client, club.public_code).status_code == 401


@pytest.mark.parametrize(
    ("values", "code", "message"),
    [
        (
            {"taken_down_at": timezone.now()},
            "club_taken_down",
            CLUB_TAKEN_DOWN_MESSAGE,
        ),
        (
            {"picture_upload_blocked": True},
            "picture_upload_blocked",
            PICTURE_UPLOAD_BLOCKED_MESSAGE,
        ),
    ],
)
def test_a_taken_down_or_blocked_club_gets_409(
    club_pictures_on: InMemoryStorage,
    values: dict[str, object],
    code: str,
    message: str,
) -> None:
    club = ClubFactory.create()
    _set(club, **values)

    response = _upload(_client(club_admin(club)), club.public_code)

    assert response.status_code == 409
    assert response.json() == {"code": code, "message": message, "errors": []}


def test_a_file_that_is_not_a_picture_is_422(club_pictures_on: InMemoryStorage) -> None:
    club = ClubFactory.create()

    response = _upload(_client(club_admin(club)), club.public_code, b"plain text")

    assert response.status_code == 422
    [error] = response.json()["errors"]
    assert error["message"] == NOT_A_PICTURE_MESSAGE
    assert stored_names(club_pictures_on) == set()


def test_a_file_that_is_too_large_is_413(club_pictures_on: InMemoryStorage) -> None:
    club = ClubFactory.create()
    client = _client(club_admin(club))

    response = _upload(client, club.public_code, b"\xff" * (5 * 1024 * 1024 + 1))

    assert response.status_code == 413
    assert response.json()["message"] == PICTURE_TOO_LARGE_MESSAGE
    response = client.generic(
        "POST",
        f"{BASE}/{club.public_code}/picture",
        b"",
        content_type="multipart/form-data; boundary=x",
        CONTENT_LENGTH=str(MAX_REQUEST_BYTES + 1),
    )
    assert response.status_code == 413
    assert response.json()["message"] == PICTURE_TOO_LARGE_MESSAGE


def test_a_picture_over_the_general_body_limit_is_accepted(
    club_pictures_on: InMemoryStorage, settings: Settings
) -> None:
    noise = Image.frombytes("RGB", (1000, 1000), bytes(range(256)) * 11719 + b"\0\0\0")
    buffer = io.BytesIO()
    noise.save(buffer, "PNG", compress_level=0)
    data = buffer.getvalue()
    assert settings.DATA_UPLOAD_MAX_MEMORY_SIZE < len(data) < 5 * 1024 * 1024
    club = ClubFactory.create()

    response = _upload(_client(club_admin(club)), club.public_code, data)

    assert response.status_code == 200


@pytest.mark.parametrize(
    ("method", "path", "exempt"),
    [
        ("POST", f"{BASE}/C-ABCD-EFGH/picture", True),
        ("POST", f"{BASE}/C-ABCD-EFGH/picture/", True),
        ("POST", "/api/v1/me/player/picture", True),
        ("PUT", f"{BASE}/C-ABCD-EFGH/picture", False),
        ("PATCH", f"{BASE}/C-ABCD-EFGH", False),
        ("POST", f"{BASE}/C-ABCD-EFGH", False),
        ("POST", BASE, False),
        ("POST", f"{BASE}/picture", False),
        ("POST", f"{BASE}//picture", False),
        ("POST", f"{BASE}/C-ABCD-EFGH/other/picture", False),
        ("POST", f"{BASE}/C-ABCD-EFGH/picture/reports", False),
        ("POST", f"{BASE}/C-ABCD-EFGH/pictures", False),
        ("POST", "/other/api/v1/clubs/C-ABCD-EFGH/picture", False),
        ("POST", "/api/v1/players/P-ABCD-EFGH/picture", False),
        ("POST", "/api/v1/players/P-ABCD-EFGH/picture/reports", False),
    ],
)
def test_only_the_upload_routes_take_a_large_body(
    method: str, path: str, exempt: bool
) -> None:
    request: HttpRequest = RequestFactory().generic(method, path)

    assert is_upload(request) is exempt


def test_a_large_body_on_another_club_route_is_refused(
    club_pictures_on: InMemoryStorage, settings: Settings
) -> None:
    club = club_with_picture()

    response = _player_client().generic(
        "POST",
        f"{BASE}/{club.public_code}/picture/reports",
        b"",
        content_type="application/json",
        CONTENT_LENGTH=str(settings.DATA_UPLOAD_MAX_MEMORY_SIZE + 1),
    )

    assert response.status_code == 413


def test_a_storage_failure_is_503(
    club_pictures_on: InMemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    club = club_with_picture()

    class Broken(InMemoryStorage):
        def _open(self, name: str, mode: str = "rb") -> Any:
            raise RuntimeError(f"cannot reach {name}")

        def _save(self, name: str, content: Any) -> str:
            raise RuntimeError(f"cannot reach {name}")

    monkeypatch.setattr(pictures, "picture_storage", Broken)

    for response in (
        _upload(_client(club_admin(club)), club.public_code),
        _player_client().get(_url(club)),
    ):
        assert response.status_code == 503
        assert response.json()["message"] == STORAGE_FAILED_MESSAGE
        assert club.picture_key not in response.content.decode()


def test_uploads_have_their_own_day_limit(
    club_pictures_on: InMemoryStorage, settings: Settings
) -> None:
    settings.API_CLUB_PICTURE_THROTTLE_PER_DAY = 1
    settings.API_PROFILE_PICTURE_THROTTLE_PER_DAY = 1
    settings.PROFILE_PICTURES_ENABLED = True
    club = ClubFactory.create()
    client = _client(club_admin(club))
    own = SimpleUploadedFile("a.jpg", jpeg_bytes())
    assert client.post("/api/v1/me/player/picture", {"file": own}).status_code == 200

    assert _upload(client, club.public_code).status_code == 200
    assert _upload(client, club.public_code).status_code == 429


# Replace and remove


def test_a_replaced_or_removed_picture_is_404_at_once(
    club_pictures_on: InMemoryStorage, django_capture_on_commit_callbacks: Any
) -> None:
    club = club_with_picture()
    client = _client(club_admin(club))
    viewer = _player_client()
    old = _url(club)
    assert viewer.get(old).status_code == 200

    with django_capture_on_commit_callbacks(execute=True):
        new = _upload(client, club.public_code, jpeg_bytes("blue")).json()["picture"]

    assert viewer.get(old).status_code == 404
    assert viewer.get(new["large"]).status_code == 200

    with django_capture_on_commit_callbacks(execute=True):
        response = client.delete(f"{BASE}/{club.public_code}/picture")

    assert response.status_code == 204
    assert viewer.get(new["large"]).status_code == 404
    assert viewer.get(f"{BASE}/{club.public_code}").json()["picture"] is None
    assert stored_names(club_pictures_on) == set()
    # With none too.
    assert client.delete(f"{BASE}/{club.public_code}/picture").status_code == 204


# Who sees it


def test_any_signed_in_account_sees_the_picture(
    club_pictures_on: InMemoryStorage,
) -> None:
    club = club_with_picture()
    client = _client(UserFactory.create())

    picture = client.get(f"{BASE}/{club.public_code}").json()["picture"]

    assert picture == {"small": _url(club, 128), "large": _url(club, 512)}
    for size in (128, 512):
        response = client.get(_url(club, size))
        assert response.status_code == 200
        assert response["Content-Type"] == "image/webp"
        assert response["Cache-Control"] == "private, no-cache"
        assert response["X-Content-Type-Options"] == "nosniff"
        with Image.open(io.BytesIO(response.content)) as image:
            assert image.size == (size, size)


def test_my_clubs_hold_the_picture(club_pictures_on: InMemoryStorage) -> None:
    club = club_with_picture()

    [listed] = _client(club_admin(club)).get(BASE).json()

    assert listed["picture"] == {"small": _url(club, 128), "large": _url(club, 512)}


def test_the_etag_gives_304_without_reading_the_storage(
    club_pictures_on: InMemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    club = club_with_picture()
    client = _player_client()
    tag = client.get(_url(club))["ETag"]

    def fail(key: str, size: int) -> bytes:
        raise AssertionError("the storage was read")

    monkeypatch.setattr(pictures, "read_object", fail)
    response = client.get(_url(club), HTTP_IF_NONE_MATCH=f"W/{tag}")

    assert response.status_code == 304
    assert response.content == b""
    assert response["Cache-Control"] == "private, no-cache"
    # The check of who may see it comes first.
    _set(club, taken_down_at=timezone.now())
    assert client.get(_url(club), HTTP_IF_NONE_MATCH=tag).status_code == 404


@pytest.mark.parametrize("version", ["0" * 32, "not-a-version", "é"])
def test_a_wrong_version_is_404(
    club_pictures_on: InMemoryStorage, version: str
) -> None:
    club = club_with_picture()

    response = _player_client().get(f"{BASE}/{club.public_code}/picture/{version}/128")

    assert response.status_code == 404


def test_a_club_without_a_picture_or_with_a_lost_object_is_404(
    club_pictures_on: InMemoryStorage,
) -> None:
    without, lost = ClubFactory.create(), club_with_picture()
    pictures.delete_objects(lost.picture_key)
    client = _player_client()

    for code, version in ((without.public_code, "0" * 32), (UNKNOWN, "0" * 32)):
        assert client.get(f"{BASE}/{code}/picture/{version}/128").json() == NOT_FOUND
    assert client.get(_url(lost)).json() == NOT_FOUND


# Reports


def test_a_report_is_201_once(club_pictures_on: InMemoryStorage) -> None:
    club = club_with_picture()
    reporter = PlayerFactory.create().account
    client = _client(reporter)

    response = _report(client, club.public_code, "shows_a_person")

    assert response.status_code == 201
    report = ClubPictureReport.objects.get()
    assert report.reporter_id == reporter.pk
    body = response.json()
    assert set(body) == {"club", "reason", "created_at"}
    assert body["club"] == club.public_code
    assert body["reason"] == "shows_a_person"

    again = _report(client, club.public_code)
    assert again.status_code == 409
    assert again.json()["code"] == "picture_report_exists"


def test_a_picture_that_cannot_be_seen_cannot_be_reported(
    club_pictures_on: InMemoryStorage,
) -> None:
    club = club_with_picture()
    client = _player_client()

    assert _report(client, UNKNOWN).json() == NOT_FOUND
    assert _report(client, ClubFactory.create().public_code).json() == NOT_FOUND
    without_player = _client(UserFactory.create())
    assert _report(without_player, club.public_code).json() == NOT_FOUND
    assert _report(client, club.public_code, "made_up").status_code == 422


def test_reports_have_their_own_day_limit(
    club_pictures_on: InMemoryStorage, settings: Settings
) -> None:
    settings.API_CLUB_PICTURE_REPORT_THROTTLE_PER_DAY = 1
    client = _player_client()

    assert _report(client, club_with_picture().public_code).status_code == 201
    assert _report(client, club_with_picture().public_code).status_code == 429


# The switch


def test_the_switch_off_hides_and_refuses_and_still_removes(
    club_pictures_on: InMemoryStorage,
    settings: Settings,
    django_capture_on_commit_callbacks: Any,
) -> None:
    club = club_with_picture()
    admin = _client(club_admin(club))
    settings.CLUB_PICTURES_ENABLED = False
    # Profile pictures are on in production, and turn on nothing here.
    settings.PROFILE_PICTURES_ENABLED = True

    assert admin.get(f"{BASE}/{club.public_code}").json()["picture"] is None
    assert admin.get(BASE).json()[0]["picture"] is None
    assert admin.get(_url(club)).status_code == 404
    for response in (
        _upload(admin, club.public_code),
        _report(_player_client(), club.public_code),
    ):
        assert response.status_code == 403
        assert response.json()["message"] == PICTURES_DISABLED_MESSAGE
    with django_capture_on_commit_callbacks(execute=True):
        assert admin.delete(f"{BASE}/{club.public_code}/picture").status_code == 204
    assert stored_names(club_pictures_on) == set()


def test_the_switch_off_says_nothing_about_a_taken_down_club(
    picture_storage: InMemoryStorage,
) -> None:
    club = ClubFactory.create()
    _set(club, taken_down_at=timezone.now())
    account = UserFactory.create()
    enroll_totp(account)
    client = _client(account)

    for send in (_upload, _report):
        hidden, unknown = send(client, club.public_code), send(client, UNKNOWN)
        assert hidden.status_code == unknown.status_code
        assert hidden.json() == unknown.json()


def test_club_pictures_work_with_profile_pictures_off(
    club_pictures_on: InMemoryStorage, settings: Settings
) -> None:
    assert settings.PROFILE_PICTURES_ENABLED is False
    club = club_with_picture()
    client = _player_client()

    assert client.get(_url(club)).status_code == 200
    own = SimpleUploadedFile("a.jpg", jpeg_bytes())
    assert client.post("/api/v1/me/player/picture", {"file": own}).status_code == 403
