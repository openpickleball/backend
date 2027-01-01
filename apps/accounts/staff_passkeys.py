"""Which staff are ready for an admin that takes only a passkey (issue #979,
ADR 0158).

``ADMIN_REQUIRE_PASSKEY`` locks out staff who have no passkey, so the
``check_staff_passkeys`` command asks here first. Ready means that the Account
has a passkey and has used one: adding one proves nothing about signing in with
it. A passkey login, the step after a password, and a reauthentication each
count as a use, from the OPEN app as much as from the admin. It may also have
been a touch without a PIN from before the person was staff, which the admin
refuses. So only opening the production admin with the passkey proves that it
works there.

The number of passkeys is for the person to compare with their own list: one
that somebody else added with a phished code stays trusted.

Reads only. It tells an Account by its row id, for the console alone, and never
an email or a name.
"""

from dataclasses import dataclass

from allauth.mfa.models import Authenticator
from django.contrib.auth import get_user_model
from django.db.models import Count, Q


@dataclass(frozen=True, slots=True)
class StaffPasskeys:
    """One active staff member or superuser."""

    account_id: int
    # The admin opens to staff only, so not to a superuser without it.
    is_staff: bool
    passkeys: int
    used: int

    @property
    def ready(self) -> bool:
        return self.used > 0


def staff_passkeys() -> list[StaffPasskeys]:
    """Every active staff member and superuser, by Account id, in one query."""
    passkey = Q(authenticator__type=Authenticator.Type.WEBAUTHN)
    rows = (
        get_user_model()
        .objects.filter(Q(is_staff=True) | Q(is_superuser=True), is_active=True)
        .annotate(
            passkeys=Count("authenticator", filter=passkey),
            used=Count(
                "authenticator",
                filter=passkey & Q(authenticator__last_used_at__isnull=False),
            ),
        )
        .order_by("pk")
        .values_list("pk", "is_staff", "passkeys", "used")
    )
    return [StaffPasskeys(*row) for row in rows]
