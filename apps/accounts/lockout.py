"""allauth's failed login lockout, answered with 429 (#100, ADR 0047).

allauth refuses a request over ``login_failed`` (per client IP, and per
address or MFA user) with a 400 and ``too_many_login_attempts``, like a
wrong password or code. OPEN's login, MFA login stage, password
reauthentication, and MFA reauthentication views take
``LockoutAnswers429`` first in their bases, so that lockout answers with
allauth's own 429, as every other rate limit does.

Each refusal is also counted for the staff Security tab (#816, ADR 0165), by
the error's code alone. A known, an unknown, and a non-canonical address get
the same code, so nothing here can tell them apart, and the count is written
after the answer was sent (``config/security_counts.py``).
"""

from typing import TYPE_CHECKING, ClassVar, Final

from allauth.headless.base.response import RateLimitResponse

from config import security_counts
from config.security_counts import Kind

if TYPE_CHECKING:
    from allauth.headless.internal.restkit import inputs
    from django.http import HttpRequest, HttpResponseBase

TOO_MANY_LOGIN_ATTEMPTS = "too_many_login_attempts"
# The second is the lockout's code when a wrong code while adding an app
# hits it.
_LOCKOUT_CODES: Final = frozenset({TOO_MANY_LOGIN_ATTEMPTS, "rate_limited"})
# A wrong password or an unknown address, a wrong password at
# reauthentication, and a wrong code or a refused passkey. Malformed input has
# other codes, except in a passkey.
_FAILURE_CODES: Final = frozenset(
    {"email_password_mismatch", "incorrect_password", "incorrect_code"}
)


def error_codes(form: "inputs.Input") -> set[str]:
    """Every error code on ``form``, its non-field errors included."""
    return {
        str(error.code)
        for errors in form.errors.as_data().values()
        for error in errors
        if error.code
    }


def _count(codes: set[str], failure: Kind | None) -> None:
    if codes & _LOCKOUT_CODES:
        security_counts.note(Kind.RATE_LIMITED, "login_failed")
    elif failure is not None and codes & _FAILURE_CODES:
        security_counts.note(failure)


class CountsFailures:
    """A headless view that counts its failures. Its answers are allauth's."""

    # What a failure counts as. None counts only the lockout.
    failure: ClassVar[Kind | None] = None

    def handle_invalid_input(self, input: "inputs.Input") -> "HttpResponseBase":
        _count(error_codes(input), self.failure)
        invalid: HttpResponseBase = super().handle_invalid_input(input)  # type: ignore[misc]
        return invalid


class LockoutAnswers429:
    """A headless view whose lockout refusal is allauth's 429. It counts its
    failures too."""

    request: "HttpRequest"
    failure: ClassVar[Kind]

    def handle_invalid_input(self, input: "inputs.Input") -> "HttpResponseBase":
        codes = error_codes(input)
        _count(codes, self.failure)
        if TOO_MANY_LOGIN_ATTEMPTS in codes:
            limited: HttpResponseBase = RateLimitResponse(self.request)
            return limited
        invalid: HttpResponseBase = super().handle_invalid_input(input)  # type: ignore[misc]
        return invalid
