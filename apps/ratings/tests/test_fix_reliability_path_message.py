"""A malformed reliability path is refused with its own message (#567).

``JSONField`` replaces the message of any validator error whose code is
"invalid" with "Value must be valid JSON.", which is wrong for a value that
is valid JSON but not a reliability path. Made-up data only.
"""

from typing import Any

import pytest
from django.core.exceptions import ValidationError

from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingState
from apps.ratings.tests.factories import STORED_RELIABILITY_PATH, state_values


@pytest.mark.django_db
@pytest.mark.parametrize("path", [{}, STORED_RELIABILITY_PATH | {"target": "x"}])
def test_a_malformed_path_names_what_is_wrong(path: dict[str, Any]) -> None:
    state = RatingState(
        player=PlayerFactory.create(), **state_values(), reliability_path=path
    )

    with pytest.raises(ValidationError) as refused:
        state.full_clean()

    assert refused.value.message_dict == {
        "reliability_path": ["Give the engine's reliability path."]
    }
