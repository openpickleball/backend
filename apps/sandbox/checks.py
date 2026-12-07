"""The refusal every sandbox command shares (#74, ADR 0114)."""

from django.conf import settings
from django.core.management.base import CommandError


def require_sandbox(command: str) -> None:
    """Raise ``CommandError`` unless this deployment is a sandbox:
    ``OPEN_SANDBOX`` and DEBUG both on. Production runs with DEBUG off and
    never sets ``OPEN_SANDBOX``, so a sandbox command never touches it."""
    if not settings.OPEN_SANDBOX:
        raise CommandError(
            f"{command} runs only in a local partner sandbox, with OPEN_SANDBOX "
            "on (see docs/partners/sandbox.md)."
        )
    if not settings.DEBUG:
        raise CommandError(
            f"{command} runs only in a local partner sandbox, with DJANGO_DEBUG "
            "on (see docs/partners/sandbox.md)."
        )
