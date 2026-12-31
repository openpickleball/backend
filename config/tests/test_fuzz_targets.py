"""The fuzz targets work, on random input and without Atheris (#401).

The Fuzz workflow searches for input that breaks a parser. These tests
keep its targets honest: each one passes on the parsers as they are, gets
past the parser's first checks often enough to be worth running, and fails
when its parser is broken.
"""

import importlib.util
import random
import re
import socket
from collections.abc import Callable
from typing import Any

import pytest
from django.core.exceptions import ValidationError

from apps.accounts import validators
from apps.accounts.validators import normalize_email_address, normalized_email_errors
from apps.matches import csv_format, submission_format
from apps.matches.csv_format import CsvFileError, parse_results_csv
from apps.matches.submission_format import MatchSubmissionIn
from apps.outbound_http import client
from apps.outbound_http.client import DestinationRefused, validate_url
from apps.public_ids import codes
from apps.public_ids.codes import CodeType, normalize
from config import api_errors
from fuzz import PARSER_MODULES, TARGET_NAMES, targets
from fuzz.targets import (
    MARKER,
    TARGETS,
    CodeInput,
    CsvInput,
    EmailInput,
    SubmissionInput,
    TargetFailure,
)

INPUTS = 400


class RandomReader:
    """Stands in for Atheris's ``FuzzedDataProvider``."""

    def __init__(self, seed: int) -> None:
        self._random = random.Random(seed)  # noqa: S311 - repeatable test input

    def ConsumeIntInRange(self, low: int, high: int, /) -> int:
        return self._random.randint(low, high)

    def ConsumeUnicode(self, count: int, /) -> str:
        limit = self._random.choice([0x7F, 0xFFFF, 0x10FFFF])
        length = self._random.randint(0, count)
        return "".join(chr(self._random.randint(0, limit)) for _ in range(length))

    def ConsumeBytes(self, count: int, /) -> bytes:
        return self._random.randbytes(self._random.randint(0, count))

    def ConsumeFloat(self) -> float:
        return self._random.choice([0.5, -1.0, 1e308, float("inf"), float("nan")])


class EmptyReader:
    """A reader whose data has run out."""

    def ConsumeIntInRange(self, low: int, high: int, /) -> int:
        return low

    def ConsumeUnicode(self, count: int, /) -> str:
        return ""

    def ConsumeBytes(self, count: int, /) -> bytes:
        return b""

    def ConsumeFloat(self) -> float:
        return 0.0


def _values(name: str, count: int = INPUTS) -> list[Any]:
    return [TARGETS[name].build(RandomReader(seed)) for seed in range(count)]


def _check_all(name: str, values: list[Any]) -> None:
    for value in values:
        TARGETS[name].check(value)


def test_every_target_is_named() -> None:
    assert tuple(TARGETS) == TARGET_NAMES


@pytest.mark.parametrize("module", PARSER_MODULES)
def test_every_watched_module_exists(module: str) -> None:
    assert importlib.util.find_spec(module) is not None


@pytest.fixture
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        pytest.fail("a fuzz target used the network")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)


@pytest.mark.usefixtures("_no_network")
@pytest.mark.parametrize("name", TARGET_NAMES)
def test_a_target_passes_on_random_input(name: str) -> None:
    # Without the django_db mark, pytest-django refuses every query.
    _check_all(name, _values(name))


@pytest.mark.parametrize("name", TARGET_NAMES)
def test_a_target_passes_when_its_data_runs_out(name: str) -> None:
    TARGETS[name].check(TARGETS[name].build(EmptyReader()))


@pytest.mark.parametrize("name", TARGET_NAMES)
def test_a_printed_value_builds_the_same_value(name: str) -> None:
    for value in _values(name, 50):
        assert eval(ascii(value), vars(targets)) == value  # noqa: S307 - our own repr


def _code_passes(value: CodeInput) -> bool:
    return normalize(value.raw, CodeType[value.code_type]) is not None


def _email_passes(value: EmailInput) -> bool:
    return not normalized_email_errors(normalize_email_address(value.raw))


def _csv_has_a_match(value: CsvInput) -> bool:
    try:
        return bool(parse_results_csv(value.data).matches)
    except CsvFileError:
        return False


def _submission_parses(value: SubmissionInput) -> bool:
    try:
        MatchSubmissionIn.model_validate_json(value.body)
    except ValueError:
        return False
    return True


def _url_passes(value: str) -> bool:
    try:
        validate_url(value)
    except DestinationRefused:
        return False
    return True


@pytest.mark.parametrize(
    ("name", "passes", "least"),
    [
        ("codes", _code_passes, 100),
        ("email", _email_passes, 100),
        ("csv", _csv_has_a_match, 100),
        ("submission", _submission_parses, 40),
        ("url", _url_passes, 25),
    ],
)
def test_enough_inputs_pass_and_enough_are_refused(
    name: str, passes: Callable[[Any], bool], least: int
) -> None:
    passed = sum(passes(value) for value in _values(name))

    assert least <= passed <= INPUTS - least


def _echo_input(error: dict[str, Any]) -> list[api_errors.FieldError]:
    return [
        api_errors.FieldError(
            field="body", code="invalid", message=str(error.get("input"))
        )
    ]


def _with_any_prefix(raw: str, code_type: CodeType) -> str | None:
    """``normalize`` that reads a code after another type's prefix."""
    typed = raw.lstrip(" -")
    other = any(typed[:1].upper() == kind.prefix for kind in CodeType)
    return normalize(raw, code_type) or (
        normalize(typed[1:], code_type) if other else None
    )


def _as_any_type(raw: str, code_type: CodeType) -> str | None:
    """``normalize`` that takes a code of every type."""
    return next((code for kind in CodeType if (code := normalize(raw, kind))), None)


def _without_the_ascii_rule(normalized: str) -> list[ValidationError]:
    return [
        error
        for error in normalized_email_errors(normalized)
        if error.code != "email_not_ascii"
    ]


@pytest.mark.parametrize(
    ("name", "module", "attribute", "broken", "caught"),
    [
        pytest.param(
            "codes", codes, "is_valid", lambda text: True, TargetFailure, id="check"
        ),
        pytest.param(
            "codes", codes, "_LOOKALIKES", {}, TargetFailure, id="look-alike letters"
        ),
        pytest.param(
            "codes",
            targets,
            "normalize",
            _with_any_prefix,
            TargetFailure,
            id="another type's prefix",
        ),
        pytest.param(
            "email",
            validators,
            "nfkc",
            lambda text: text,
            TargetFailure,
            id="normalization",
        ),
        pytest.param(
            "email",
            validators,
            "EMAIL_MAX_LENGTH",
            10_000,
            TargetFailure,
            id="email length",
        ),
        pytest.param(
            "email",
            targets,
            "normalized_email_errors",
            _without_the_ascii_rule,
            TargetFailure,
            id="look-alike address",
        ),
        pytest.param(
            "csv",
            csv_format,
            "_SCORE",
            re.compile(r"[^,]*"),
            ValueError,
            id="score cells",
        ),
        pytest.param(
            "csv",
            csv_format,
            "normalize",
            _as_any_type,
            TargetFailure,
            id="another type's code",
        ),
        pytest.param(
            "csv",
            csv_format,
            "UNKNOWN_PLAYER_MESSAGE",
            f"No player has {MARKER}.",
            TargetFailure,
            id="echoed cell",
        ),
        pytest.param(
            "csv",
            csv_format,
            "check_start_date",
            lambda started, played_on: None,
            TargetFailure,
            id="start time cell on another date",
        ),
        pytest.param(
            "submission",
            api_errors,
            "_field_errors",
            _echo_input,
            TargetFailure,
            id="echoed value",
        ),
        pytest.param(
            "submission",
            submission_format,
            "_has_control",
            lambda value: False,
            (TargetFailure, UnicodeEncodeError),
            id="control characters",
        ),
        pytest.param(
            "submission",
            submission_format,
            "check_start_date",
            lambda started, played_on: None,
            TargetFailure,
            id="start time on another date",
        ),
        pytest.param(
            "url",
            client,
            "is_allowed_address",
            lambda address: True,
            TargetFailure,
            id="private address",
        ),
        pytest.param(
            "url",
            client,
            "_looks_numeric",
            lambda host: False,
            TargetFailure,
            id="numeric host",
        ),
        pytest.param(
            "url",
            client,
            "_has_bad_character",
            lambda url: False,
            TargetFailure,
            id="backslash",
        ),
    ],
)
def test_a_target_fails_when_its_parser_is_broken(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    module: object,
    attribute: str,
    broken: object,
    caught: type[Exception] | tuple[type[Exception], ...],
) -> None:
    values = _values(name)
    monkeypatch.setattr(module, attribute, broken)

    with pytest.raises(caught):
        _check_all(name, values)
