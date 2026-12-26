"""The card's frame is not called an OPEN rating in the pilot (#858).

``/embed/v2/card.js`` names the frame, and a screen reader reads that name
out. Once ``PILOT_OPEN`` is on it must not say "OPEN rating".
"""

import hashlib
from pathlib import Path

import pytest
from django.test import Client
from pytest_django.fixtures import Settings

from apps.embed import views

URL = "/embed/v2/card.js"
SOURCE = Path(views.__file__).with_name("card_v2.js").read_bytes()
SOURCE_ETAG = f'"{hashlib.sha256(SOURCE).hexdigest()}"'
OLD_TITLE = b'frame.title = "OPEN rating";'
PILOT_TITLE = b'frame.title = "Pilot rating from OPEN";'


def test_before_the_pilot_the_script_is_the_file() -> None:
    response = Client().get(URL)

    assert response.content == SOURCE
    assert response["ETag"] == SOURCE_ETAG


def test_in_the_pilot_only_the_frame_title_changes(settings: Settings) -> None:
    settings.PILOT_OPEN = True

    response = Client().get(URL)

    assert SOURCE.count(OLD_TITLE) == 1
    assert response.content == SOURCE.replace(OLD_TITLE, PILOT_TITLE)
    assert response["ETag"] == f'"{hashlib.sha256(response.content).hexdigest()}"'
    assert response["ETag"] != SOURCE_ETAG
    assert response["Cache-Control"] == "public, max-age=3600"


def test_a_browser_with_the_old_script_gets_the_new_one(settings: Settings) -> None:
    settings.PILOT_OPEN = True

    old = Client().get(URL, headers={"If-None-Match": SOURCE_ETAG})
    new = Client().get(URL, headers={"If-None-Match": Client().get(URL)["ETag"]})

    assert old.status_code == 200
    assert PILOT_TITLE in old.content
    assert new.status_code == 304


def test_without_the_label_the_pilot_changes_no_script(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.PILOT_OPEN = True
    monkeypatch.setattr("apps.embed.views.DEMONSTRATION_RATINGS", False)

    assert Client().get(URL).content == SOURCE


def test_the_first_script_never_changes(settings: Settings) -> None:
    before = Client().get("/embed/v1/card.js")
    settings.PILOT_OPEN = True
    after = Client().get("/embed/v1/card.js")

    assert (after.content, after["ETag"]) == (before.content, before["ETag"])
