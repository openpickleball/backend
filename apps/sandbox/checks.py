"""Whether this deployment is a sandbox, and the refusal every sandbox
command shares (#74, ADR 0114)."""

from django.conf import settings
from django.core.management.base import CommandError


def in_sandbox() -> bool:
    """Whether this deployment is a sandbox: ``OPEN_SANDBOX`` and DEBUG both
    on. Settings refuse ``OPEN_SANDBOX`` with DEBUG off, so one wrong value
    in production never makes this true. Read at each call."""
    return bool(settings.OPEN_SANDBOX and settings.DEBUG)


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
