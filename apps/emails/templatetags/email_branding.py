"""Template tags for OPEN's email layout (issue #306, ADR 0044)."""

from django import template

from apps.emails.branding import logo_url

register = template.Library()


@register.simple_tag
def email_logo_url() -> str | None:
    """The logo's absolute URL, or None when emails show no image."""
    return logo_url()
