"""OPEN's MFA login stage (#801, ADR 0047).

allauth keeps a login that waits at the MFA step in the session with the
Account's id (a provider login also has a copy of its fields, without the
password hash), and reads the Account again when the code arrives. Since
65.23 it also ends the login when the password changed, but it checks
without the Account's lock, so a reset can still commit after its check.
This stage notes the Account's session auth hash, the one Django keeps in
every signed-in session, when the login starts to wait. The MFA login
views (``apps/accounts/mfa_views.py``) compare it under the lock, and end
the login when it no longer matches. The hash stays in the session: never
log it or send it.
"""

from typing import Any

from allauth.mfa.stages import AuthenticateStage as BaseAuthenticateStage

from apps.accounts.sessions import auth_hash_matches

# The stage's own state, in the session's waiting login.
_AUTH_HASH_KEY = "open_auth_hash"


class AuthenticateStage(BaseAuthenticateStage):  # type: ignore[misc]
    """allauth's MFA login stage, tied to the password it began with."""

    def handle(self) -> tuple[Any, bool]:
        response, cont = super().handle()
        if response is not None:
            # The Account as the login read it. Do not read it again here:
            # a password changed since then must not match.
            self.state[_AUTH_HASH_KEY] = self.login.user.get_session_auth_hash()
        return response, cont

    def password_unchanged(self) -> bool:
        """Whether the Account's password is still the one the login began
        with. False with no noted hash (a login from before #801), and when
        the Account is gone."""
        if self.login.user is None:
            return False
        return auth_hash_matches(self.login.user, self.state.get(_AUTH_HASH_KEY))
