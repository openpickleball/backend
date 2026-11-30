"""The security contact the email change notice names (#420, ADR 0081).

The notice holds no link, so it shows the contact as a plain address: a
``mailto:`` contact without any query, and the default contact's address
when ``SECURITY_TXT_CONTACT`` is an https URL. Made-up data only.
"""

from typing import Any

import pytest
from django.utils import timezone

from apps.accounts.email_change import render_email_change_notice, security_contact
from apps.emails.tests.hygiene import assert_clean_message


@pytest.mark.parametrize(
    ("contact", "shown"),
    [
        ("mailto:security@example.org", "security@example.org"),
        ("mailto:security@example.org?subject=OPEN", "security@example.org"),
        ("https://example.org/security", "security@openpb.org"),
    ],
)
def test_the_contact_is_a_plain_address(
    contact: str, shown: str, settings: Any
) -> None:
    settings.SECURITY_TXT_CONTACT = contact
    settings.SECURITY_TXT_CONTACT_DEFAULT = "mailto:security@openpb.org"

    assert security_contact() == shown
    message = render_email_change_notice("old.contact@example.org", at=timezone.now())
    assert shown in str(message.body)
    assert "example.org/security" not in str(message.body)
    assert_clean_message(message)
