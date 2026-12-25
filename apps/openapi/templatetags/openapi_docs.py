"""The Swagger UI settings block of OPEN's API reference pages (#578).

Both pages, `/api/v1/docs` and allauth's `/_allauth/openapi.html`, render
their settings with this tag, so they share `swagger_settings()`: GET only
on production, never ``persistAuthorization``.
"""

from django import template
from django.utils.html import json_script
from django.utils.safestring import SafeString

from config.api_docs import swagger_settings as build_settings

register = template.Library()


@register.simple_tag
def swagger_settings(url: str) -> SafeString:
    """The settings as a JSON data block that swagger-ui-init.js reads."""
    return json_script(build_settings(url), "swagger-settings")
