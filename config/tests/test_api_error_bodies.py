"""``config.api_errors.error_body``: the error body for an exception,
built in one place for the handlers and the bulk endpoint (#72), so a
bulk failure carries exactly the body the single endpoint returns."""

from ninja.errors import ValidationError

from apps.matches.permissions import MatchPermissionDenied
from apps.matches.services import (
    DuplicateKind,
    DuplicateMatchError,
    MatchIssue,
    MatchValidationError,
)
from config.api_errors import (
    VALIDATION_ERROR_MESSAGE,
    ErrorResponse,
    FieldError,
    error_body,
)


def test_a_match_validation_error_lists_each_issue() -> None:
    error = MatchValidationError(
        [
            MatchIssue("body.games.0", "invalid_score", "Made-up fixed text."),
            MatchIssue("body.format", "invalid_choice", "Other fixed text."),
        ]
    )

    assert error_body(error) == ErrorResponse(
        code="validation_error",
        message=VALIDATION_ERROR_MESSAGE,
        errors=[
            FieldError(
                field="body.games.0",
                code="invalid_score",
                message="Made-up fixed text.",
            ),
            FieldError(
                field="body.format", code="invalid_choice", message="Other fixed text."
            ),
        ],
    )


def test_a_pydantic_error_copies_only_location_type_and_message() -> None:
    error = ValidationError(
        [
            {
                "loc": ("body", "matches", 3, "format"),
                "type": "enum",
                "msg": "Input should be 'singles' or 'doubles'",
                "input": "made-up-secret",
                "ctx": {"expected": "made-up-secret"},
            }
        ]
    )

    body = error_body(error)

    assert body == ErrorResponse(
        code="validation_error",
        message=VALIDATION_ERROR_MESSAGE,
        errors=[
            FieldError(
                field="body.matches.3.format",
                code="enum",
                message="Input should be 'singles' or 'doubles'",
            )
        ],
    )


def test_a_permission_refusal_is_forbidden_with_no_items() -> None:
    assert error_body(MatchPermissionDenied()) == ErrorResponse(
        code="forbidden", message=MatchPermissionDenied.message, errors=[]
    )


def test_a_repeated_external_id_names_the_earlier_match() -> None:
    error = DuplicateMatchError(DuplicateKind.DUPLICATE_EXTERNAL_ID, "M-0000-0000-00")

    body = error_body(error)

    assert body == ErrorResponse(
        code="duplicate_match",
        message=error.message,
        errors=[
            FieldError(
                field="external_id",
                code="duplicate_external_id",
                message=error.message,
                existing_code="M-0000-0000-00",
            )
        ],
    )


def test_an_exact_duplicate_without_a_code_has_none() -> None:
    error = DuplicateMatchError(DuplicateKind.DUPLICATE_MATCH, None)

    body = error_body(error)

    assert body is not None
    (item,) = body.errors
    assert item.field == "match"
    assert item.existing_code is None


def test_any_other_exception_has_no_body() -> None:
    assert error_body(ValueError("made-up")) is None
