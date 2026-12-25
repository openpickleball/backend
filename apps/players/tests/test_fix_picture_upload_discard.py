"""An upload leaves no orphan when a store fails partway, and never
deletes the objects a committed Player names (#169 review). The second
test runs in real transactions, with Audit Events switched off (the audit
table refuses the teardown's flush once it has a row). Made-up data;
Pillow makes every image."""

from typing import Any

import pytest
from django.core.files.base import File
from django.core.files.storage import InMemoryStorage
from pytest_django.fixtures import Settings

from apps.players import pictures
from apps.players.pictures import set_picture
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import jpeg_upload, stored_names


class _FailsOnLarge(InMemoryStorage):
    """Stores the small size, then fails on the large one."""

    def _save(self, name: str, content: File[Any]) -> str:
        if name.endswith("/512.webp"):
            raise OSError("the storage failed")
        return str(super()._save(name, content))  # type: ignore[misc]


@pytest.mark.django_db
def test_a_failure_on_the_second_size_leaves_no_object(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.PROFILE_PICTURES_ENABLED = True
    storage = _FailsOnLarge()
    monkeypatch.setattr(pictures, "picture_storage", lambda: storage)
    player = PlayerFactory.create()

    with pytest.raises(OSError):  # noqa: PT011
        set_picture(player=player, actor=player.account, file=jpeg_upload())

    assert stored_names(storage) == set()
    player.refresh_from_db()
    assert player.picture_key == ""


@pytest.mark.django_db(transaction=True)
def test_an_error_after_the_commit_keeps_the_named_objects(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.PROFILE_PICTURES_ENABLED = True
    monkeypatch.setattr(pictures, "record_event", lambda **kwargs: None)
    storage = InMemoryStorage()
    monkeypatch.setattr(pictures, "picture_storage", lambda: storage)
    player = PlayerFactory.create()
    set_picture(player=player, actor=player.account, file=jpeg_upload("red"))

    def fails() -> None:
        raise RuntimeError("a hook after the commit failed")

    monkeypatch.setattr(pictures, "_start_deletion", fails)

    with pytest.raises(RuntimeError, match="after the commit"):
        set_picture(player=player, actor=player.account, file=jpeg_upload("blue"))

    player.refresh_from_db()
    assert player.picture_key
    assert {
        f"pictures/{player.picture_key}/128.webp",
        f"pictures/{player.picture_key}/512.webp",
    } <= stored_names(storage)
