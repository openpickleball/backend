"""Every email template has a group for the daily counts (#811, OD32)."""

from pathlib import Path

import pytest
from django.conf import settings

from apps.emails.groups import group_of
from config.delivery_counts import EmailGroup

# Each template prefix. A new one needs a decision: which group is it in?
GROUPS = {
    "account/email/account_already_exists": EmailGroup.ACCOUNT,
    "account/email/email_confirmation": EmailGroup.ACCOUNT,
    "account/email/email_confirmation_signup": EmailGroup.ACCOUNT,
    "account/email/password_reset_key": EmailGroup.ACCOUNT,
    "accounts/email/email_changed": EmailGroup.ACCOUNT,
    "accounts/email/new_sign_in": EmailGroup.ACCOUNT,
    "accounts/email/sign_in_changed": EmailGroup.ACCOUNT,
    "clubs/email/club_invite": EmailGroup.ORGANIZER,
    "clubs/email/organizer_invite": EmailGroup.ORGANIZER,
    "clubs/email/review_opened": EmailGroup.ORGANIZER,
    "clubs/email/security_notice": EmailGroup.ORGANIZER,
    "clubs/email/verification_request_notice": EmailGroup.ORGANIZER,
    "exports/email/data_export_ready": EmailGroup.ACCOUNT,
    "matches/email/confirmation_request": EmailGroup.MATCH,
    "matches/email/dispute_notice": EmailGroup.MATCH,
    "matches/email/hold_notice": EmailGroup.MATCH,
    "matches/email/notice_digest": EmailGroup.MATCH,
    "matches/email/recorded_notice": EmailGroup.MATCH,
    "matches/email/void_dispute_notice": EmailGroup.MATCH,
    "matches/email/void_notice": EmailGroup.MATCH,
    "partners/email/application_approved": EmailGroup.OTHER,
    "partners/email/assistant_connected": EmailGroup.OTHER,
    "players/email/picture_removed": EmailGroup.OTHER,
    "ratings/email/rating_change": EmailGroup.MATCH,
    "webhooks/email/endpoint_disabled": EmailGroup.OTHER,
}


def test_every_template_is_listed() -> None:
    templates = Path(settings.BASE_DIR) / "templates"
    found = {
        str(path.relative_to(templates)).removesuffix("_subject.txt")
        for path in templates.glob("*/email/*_subject.txt")
    }

    assert found == set(GROUPS)


@pytest.mark.parametrize(("template", "group"), GROUPS.items())
def test_the_group_of_each_template(template: str, group: EmailGroup) -> None:
    assert group_of(template) is group


@pytest.mark.parametrize("template", ["", "someone@example.org", "accountant/email/x"])
def test_an_unknown_template_is_other(template: str) -> None:
    assert group_of(template) is EmailGroup.OTHER
