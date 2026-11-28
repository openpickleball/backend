"""A ``clubs`` value that is not a list gets its own fixed text, not the
count message (#372 review). Made-up data only."""

import pytest
from pydantic import ValidationError

from apps.clubs.schemas import OrganizerVerificationRequestIn
from apps.clubs.tests.factories import request_form_body


@pytest.mark.parametrize("value", ["C-MARKER", 7, {"a": 1}])
def test_clubs_that_are_not_a_list_get_a_type_message(value: object) -> None:
    with pytest.raises(ValidationError) as error:
        OrganizerVerificationRequestIn.model_validate(request_form_body(clubs=value))

    [item] = error.value.errors()
    assert item["loc"] == ("clubs",)
    assert item["msg"] == "Give the clubs as a list of club codes."


def test_more_than_twenty_still_gets_the_count_message() -> None:
    with pytest.raises(ValidationError) as error:
        OrganizerVerificationRequestIn.model_validate(
            request_form_body(clubs=["C-0000-0000"] * 21)
        )

    [item] = error.value.errors()
    assert item["msg"] == "Name at most 20 clubs."
