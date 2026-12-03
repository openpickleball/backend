"""Every issue from a partner correction is located under ``body`` (#33
review). Made-up data only.

``edit_match`` can report issues on fields the correction body does not
hold (``match``, ``played_at``, ``rating_format``, ``match_type``). The
partner PATCH puts every issue under ``body``, as the submission does
with ``located()``, so no issue comes back with a bare field.
"""

from typing import Any

import pytest

from apps.matches import workflow
from apps.matches.services import MatchIssue, MatchValidationError
from apps.matches.tests.test_partner_api import Scene, _scene
from apps.matches.tests.test_partner_match_changes import (
    _correction,
    _patch,
    _submit,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def scene() -> Scene:
    return _scene()


@pytest.mark.parametrize("field", ["match", "played_at", "rating_format"])
def test_an_issue_outside_the_body_fields_is_under_body(
    scene: Scene, field: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    match = _submit(scene)

    def refused(*args: Any, **kwargs: Any) -> None:
        raise MatchValidationError([MatchIssue(field, "invalid", "Made-up text.")])

    monkeypatch.setattr(workflow, "edit_match", refused)

    response = _patch(match.public_code, _correction(scene), scene.token())

    assert response.status_code == 422
    assert response.json()["errors"] == [
        {"field": f"body.{field}", "code": "invalid", "message": "Made-up text."}
    ]
