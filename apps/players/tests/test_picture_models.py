"""The profile picture fields and models (#169, ADR 0107). Made-up data only."""

import pytest
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction
from apps.players.models import (
    PRIVACY_SETTINGS,
    PictureDeletion,
    PictureReport,
    PictureReportReason,
    Player,
    PlayerPrivacy,
    Visibility,
)
from apps.players.services import _WIDEN_FROM_18_MESSAGES
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


def test_a_new_player_has_no_picture() -> None:
    player = PlayerFactory.create()
    assert player.picture_key == ""
    assert player.picture_version == ""
    assert player.picture_upload_blocked is False


def test_picture_visibility_is_a_privacy_setting_locked_before_18() -> None:
    assert "picture_visibility" in PRIVACY_SETTINGS
    assert "picture_visibility" in _WIDEN_FROM_18_MESSAGES


def test_picture_visibility_defaults_to_private() -> None:
    field = PlayerPrivacy._meta.get_field("picture_visibility")
    assert field.default == Visibility.PRIVATE
    assert getattr(field.db_default, "value", field.db_default) == (Visibility.PRIVATE)


def test_create_player_shows_an_adults_picture_setting() -> None:
    player = PlayerFactory.create()
    assert player.privacy.picture_visibility == Visibility.SIGNED_IN


def test_create_player_keeps_a_minors_picture_private() -> None:
    player = PlayerFactory.create(minor=True)
    assert player.privacy.picture_visibility == Visibility.PRIVATE


def test_the_database_fills_the_new_columns() -> None:
    # The release before this one inserts rows without the new columns
    # while a deploy rolls out.
    account = UserFactory.create()
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO players_player (account_id, display_name, public_code,"
            " first_name, last_name, birth_year, birth_month, gender_division,"
            " city, region) VALUES (%s, 'Made Up', 'P-ZZZZ-ZZZZ', NULL, NULL,"
            " NULL, NULL, '', '', '') RETURNING id",
            [account.pk],
        )
        player_id = cursor.fetchone()[0]
    stored = Player.objects.filter(pk=player_id).values_list(
        "picture_key", "picture_version", "picture_upload_blocked"
    )
    assert list(stored) == [("", "", False)]


def test_the_remove_picture_permission_exists() -> None:
    codenames = [codename for codename, _ in Player._meta.permissions]
    assert "remove_picture" in codenames


def test_one_open_report_per_reporter_and_player() -> None:
    player = PlayerFactory.create()
    reporter = PlayerFactory.create().account
    PictureReport.objects.create(
        player=player,
        reporter=reporter,
        reason=PictureReportReason.OTHER,
        picture_version="a" * 32,
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        PictureReport.objects.create(
            player=player,
            reporter=reporter,
            reason=PictureReportReason.OTHER,
            picture_version="a" * 32,
        )


def test_a_closed_report_allows_another() -> None:
    player = PlayerFactory.create()
    reporter = PlayerFactory.create().account
    PictureReport.objects.create(
        player=player,
        reporter=reporter,
        reason=PictureReportReason.OTHER,
        picture_version="a" * 32,
        closed_at=timezone.now(),
    )
    PictureReport.objects.create(
        player=player,
        reporter=reporter,
        reason=PictureReportReason.SEXUAL_CONTENT,
        picture_version="a" * 32,
    )


def test_an_unknown_reason_is_refused_by_the_database() -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        PictureReport.objects.create(
            player=PlayerFactory.create(),
            reporter=PlayerFactory.create().account,
            reason="made_up",
            picture_version="a" * 32,
        )


def test_reasons_are_fixed() -> None:
    assert set(PictureReportReason.values) == {
        "sexual_content",
        "violence_or_hate",
        "not_this_player",
        "other",
    }


def test_strings_name_no_one() -> None:
    report = PictureReport.objects.create(
        player=PlayerFactory.create(),
        reporter=PlayerFactory.create().account,
        reason=PictureReportReason.OTHER,
        picture_version="a" * 32,
    )
    deletion = PictureDeletion.objects.create(key="b" * 32)
    assert str(report) == f"Picture report {report.pk}"
    assert str(deletion) == f"Picture deletion {deletion.pk}"


def test_reports_have_only_the_view_permission() -> None:
    assert PictureReport._meta.default_permissions == ("view",)


def test_picture_audit_actions_exist() -> None:
    assert str(AuditAction.PLAYER_PICTURE_SET) == "player.picture_set"
    assert str(AuditAction.PLAYER_PICTURE_REMOVE) == "player.picture_remove"
    assert str(AuditAction.PICTURE_REPORT_CREATE) == "picture_report.create"
    assert str(AuditAction.PICTURE_REPORT_CLOSE) == "picture_report.close"
