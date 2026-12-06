"""Account deletion locks every Picture Report row it touches in one query
ordered by row id (#169 review).

It used to lock the reports the Account filed, then the reports on its own
Player. Two Accounts that reported each other's pictures, deleted at once,
then each held one row the other waited for. One ordered query takes both
sets in the same order everywhere. Made-up data only; Pillow makes every
image."""

import pytest
from django.core.files.storage import InMemoryStorage
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.deletion import delete_account
from apps.players.models import PictureReportReason, Player
from apps.players.picture_reports import report_picture
from apps.players.pictures import set_picture
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.picture_support import (
    jpeg_upload,
    picture_storage,
    pictures_on,
)

__all__ = ["picture_storage", "pictures_on"]

pytestmark = pytest.mark.django_db


def _with_picture() -> Player:
    player = PlayerFactory.create()
    return set_picture(player=player, actor=player.account, file=jpeg_upload())


def test_both_report_sets_are_locked_in_one_ordered_query(
    pictures_on: InMemoryStorage,
) -> None:
    first, second = _with_picture(), _with_picture()
    report_picture(first.pk, actor=second.account, reason=PictureReportReason.OTHER)
    report_picture(second.pk, actor=first.account, reason=PictureReportReason.OTHER)

    with CaptureQueriesContext(connection) as captured:
        delete_account(first.account, actor=first.account)

    locks = [
        query["sql"]
        for query in captured.captured_queries
        if 'FROM "players_picturereport"' in query["sql"]
        and "FOR UPDATE" in query["sql"]
    ]
    assert locks
    # The first lock names both sets in its WHERE clause, in row order.
    where = locks[0].split(" WHERE ", 1)[1]
    assert '"players_picturereport"."reporter_id"' in where
    assert '"players_picturereport"."player_id"' in where
    assert 'ORDER BY "players_picturereport"."id" ASC' in where
