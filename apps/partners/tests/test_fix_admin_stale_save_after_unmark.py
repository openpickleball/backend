"""A staff save that read an AI assistant never outlives the mark (#942).

An assistant is a public client, and its client type is read-only. The
change page wrote the client type it had loaded back when the mark was
removed before the save took its lock: the stored application was no
assistant by then, so nothing was read-only, and an ordinary application
became a public client. The save is refused with 403 and writes nothing.
Made-up data only.
"""

import pytest

from apps.clubs.tests.factories import verified_organizer
from apps.partners.approval import set_assistant
from apps.partners.tests.admin_overlap import (
    REASON,
    change_url,
    commit_before_save,
    form_data,
    staff_client,
    stored_row,
)
from apps.partners.tests.factories import assistant_application, reviewer

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("edited", [{}, {"name": "Made-up Other"}])
def test_a_form_from_before_the_mark_was_removed_is_refused(
    monkeypatch: pytest.MonkeyPatch, edited: dict[str, str]
) -> None:
    application = assistant_application(approved=False, organizer=verified_organizer())
    client = staff_client()
    data = form_data(client, application)
    commit_before_save(
        monkeypatch,
        application,
        lambda: set_assistant(
            application, actor=reviewer(), assistant=False, reason=REASON
        ),
    )
    before = stored_row(application)
    assert (before["is_assistant"], before["client_type"]) == (False, "confidential")

    response = client.post(change_url(application), {**data, **edited})

    assert stored_row(application) == before
    assert response.status_code == 403
