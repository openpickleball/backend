"""The legal agreements an Account accepts (#222, ADR 0026, #237, ADR 0082).

Sign-up requires accepting the current version of each agreement, which
settings hold (``TERMS_OF_SERVICE_VERSION``, ``PRIVACY_POLICY_VERSION``,
read through ``current_versions``). The sign-up view holds the accepted
versions in the session with the other signup details, and records them
for the new Account only (``record_acceptance``).

When a setting moves to a new version, an Account that has no row with
at least that version for the agreement is held (ADR 0082): the API
refuses it with 403 ``agreements_required`` (``config/auth.py``) until
it accepts. ``agreements_pending`` is that rule as a filter on Accounts,
so the API reads it in the MFA check's query. ``agreement_statuses``
lists each agreement for the read operation, and ``accept_pending``
records the acceptance of each pending agreement. Only the agreement
that changed is pending. Older rows stay as the history.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Exists, Max, OuterRef, Q
from django.utils import timezone

from apps.accounts.models import Agreement, AgreementAcceptance

if TYPE_CHECKING:
    from django.contrib.auth.base_user import AbstractBaseUser


def current_versions() -> dict[str, int]:
    """Each agreement's current version, keyed by its value."""
    return {
        Agreement.TERMS_OF_SERVICE.value: settings.TERMS_OF_SERVICE_VERSION,
        Agreement.PRIVACY_POLICY.value: settings.PRIVACY_POLICY_VERSION,
    }


def record_acceptance(
    account: "AbstractBaseUser", versions: dict[str, int], accepted_at: datetime
) -> None:
    """Record that ``account`` accepted each agreement's version at
    ``accepted_at``. Call it in the transaction that created the Account,
    or, for a later acceptance, under the Account's row lock
    (``accept_pending``)."""
    AgreementAcceptance.objects.bulk_create(
        AgreementAcceptance(
            account_id=account.pk,
            agreement=agreement,
            version=version,
            accepted_at=accepted_at,
        )
        for agreement, version in versions.items()
    )


def agreements_pending() -> Q:
    """The Accounts that must accept an agreement again, as a filter.

    An Account matches when, for some agreement, it has no row whose
    version is at least the current one. A row for a later version
    counts, so rolling a setting back holds nobody.
    """
    pending = Q()
    for agreement, version in current_versions().items():
        accepted = AgreementAcceptance.objects.filter(
            account_id=OuterRef("pk"), agreement=agreement, version__gte=version
        )
        pending |= Q(~Exists(accepted))
    return pending


@dataclass(frozen=True)
class AgreementStatus:
    """One agreement, its current version, the highest version the Account
    accepted (None when it accepted none), and whether it must accept the
    current one."""

    agreement: str
    current_version: int
    accepted_version: int | None
    pending: bool


def agreement_statuses(account: "AbstractBaseUser") -> list[AgreementStatus]:
    """Each agreement's status for ``account``, in ``current_versions``
    order. One query."""
    accepted: dict[str, int] = dict(
        AgreementAcceptance.objects.filter(account_id=account.pk)
        .values("agreement")
        .annotate(highest=Max("version"))
        .values_list("agreement", "highest")
    )
    return [
        AgreementStatus(
            agreement=agreement,
            current_version=version,
            accepted_version=accepted.get(agreement),
            pending=accepted.get(agreement, 0) < version,
        )
        for agreement, version in current_versions().items()
    ]


class AgreementsNotAccepted(Exception):
    """A pending agreement was not accepted. ``agreements`` names each one,
    in ``current_versions`` order."""

    def __init__(self, agreements: list[str]) -> None:
        super().__init__("A pending agreement was not accepted.")
        self.agreements = agreements


class AccountGone(Exception):
    """The Account was deleted or deactivated before the acceptance."""


def accept_pending(
    account: "AbstractBaseUser", accepted: Mapping[str, object]
) -> list[AgreementStatus]:
    """Record ``account``'s acceptance of each pending agreement.

    ``accepted`` maps an agreement's value to the client's answer, any
    JSON value. Each pending agreement must be exactly True (never a
    string or number that reads as true), or ``AgreementsNotAccepted`` names
    the ones that are not and nothing is written. An answer for an
    agreement that is not pending is ignored. Each pending agreement gets
    one new row with its current version and the time, in one
    transaction. With nothing pending, nothing is written.

    The Account row is locked ``FOR NO KEY UPDATE`` first and the pending
    agreements are read under the lock, so two accepts at once write one
    row per agreement, never a unique constraint error. The lock waits on
    Account deletion (``FOR UPDATE``); an Account that is no longer
    active raises ``AccountGone``. Returns the statuses after the change.
    """
    with transaction.atomic():
        active = (
            get_user_model()
            .objects.select_for_update(no_key=True)
            .filter(pk=account.pk, is_active=True)
            .values_list("pk", flat=True)
            .first()
        )
        if active is None:
            raise AccountGone
        pending = [status for status in agreement_statuses(account) if status.pending]
        refused = [
            status.agreement
            for status in pending
            if accepted.get(status.agreement) is not True
        ]
        if refused:
            raise AgreementsNotAccepted(refused)
        if pending:
            record_acceptance(
                account,
                {status.agreement: status.current_version for status in pending},
                timezone.now(),
            )
    return agreement_statuses(account)
