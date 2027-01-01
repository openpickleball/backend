"""Partner application tasks (#52, #557, #945), on the default queue."""

import logging

from celery import shared_task
from django.utils import timezone
from oauth2_provider.models import clear_expired

from apps.partners.assistant_connections import (
    delete_ended as delete_ended_connections,
)
from apps.partners.exchange_alert import check_failed_exchanges
from apps.partners.linking import (
    delete_ended_assistant_consents,
    delete_expired_link_requests,
)
from apps.partners.token_exchange import delete_expired_api_tokens
from apps.partners.trials import end_direct_trials as end_trials

logger = logging.getLogger(__name__)


class ClearTokensFailed(Exception):
    """Clearing expired tokens failed, without the error's text.

    Holds only the error's class, so Celery's worker log never prints the
    original text, which can quote values.
    """

    def __init__(self, error_class: str) -> None:
        super().__init__(f"Clearing expired tokens failed ({error_class}).")
        self.error_class = error_class


@shared_task(
    name="apps.partners.tasks.clear_expired_tokens",
    soft_time_limit=540,
    time_limit=600,
)
def clear_expired_tokens() -> None:
    """Delete expired OAuth tokens and grants, as ``cleartokens`` does.

    Runs django-oauth-toolkit's ``clear_expired()``, which deletes expired
    access tokens with no refresh token, expired ID tokens with no access
    token, expired grants (the ``Grant`` model only, never a
    ``DeviceGrant``), and orphaned refresh tokens. Expired access tokens
    that still have a refresh token stay, and so do revoked refresh
    tokens while ``REFRESH_TOKEN_REUSE_PROTECTION`` is on and no refresh
    token lifetime is set, since they let a reused token revoke its
    family. It also deletes expired Log in with OPEN link requests
    (``apps.partners.linking``, #75), the connections and consents of AI
    assistants past their 90 days (#944, ADR 0191), and the MCP server's
    expired API tokens (``apps.partners.token_exchange``, #945), each even
    when another step failed. Beat runs it daily. Takes no arguments and
    returns nothing, so nothing personal reaches the worker log. Safe to
    run twice. An error is logged by class only and replaced by a
    fixed-text ``ClearTokensFailed``; the next daily run tries again.
    """
    failed: str | None = None
    for step in (
        delete_expired_api_tokens,
        clear_expired,
        delete_expired_link_requests,
        delete_ended_connections,
        delete_ended_assistant_consents,
    ):
        try:
            step()
        except Exception as exc:
            failed = failed or type(exc).__name__
    if failed is not None:
        logger.error("Clearing expired tokens failed (%s).", failed)
        raise ClearTokensFailed(failed) from None


@shared_task(
    name="apps.partners.tasks.end_direct_trials",
    soft_time_limit=240,
    time_limit=300,
)
def end_direct_trials() -> int:
    """End the trial of each Partner Application with direct authority
    that meets every condition (#557, ADR 0128).

    Beat runs it daily. Takes no arguments and returns only the count
    ended. Safe to run twice: each end is checked again under the
    application's row lock.
    """
    return end_trials()


@shared_task(
    name="apps.partners.tasks.check_token_exchange_failures",
    soft_time_limit=50,
    time_limit=60,
)
def check_token_exchange_failures() -> None:
    """Log an error when failed token exchanges jump (#945,
    ``apps.partners.exchange_alert``). Beat runs it every 15 minutes."""
    check_failed_exchanges(timezone.now())
