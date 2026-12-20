"""Codes joined with no separator do not hide a security rule (#492).

Ruff honors each code in ``# noqa: RUF100S311`` and only warns, so the
reason check must not read such a mark as one harmless code.
"""

import pytest

from config.tests.test_noqa_reasons import _problem


@pytest.mark.parametrize(
    "comment",
    [
        "# noqa: RUF100S311",
        "# noqa: E731S311",
        "# noqa: S311RUF100 - retry jitter, not a secret",
        "# noqa: E501, RUF100S311",
        "# noqa: RUF100S311 - retry jitter, not a secret",
    ],
)
def test_joined_codes_are_refused(comment: str) -> None:
    assert _problem(comment) is not None
