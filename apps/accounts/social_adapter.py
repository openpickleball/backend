"""OPEN's django-allauth social account adapter (``SOCIALACCOUNT_ADAPTER``,
#176, ADR 0151)."""

from allauth.socialaccount.adapter import DefaultSocialAccountAdapter


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    """allauth's social account adapter, with OPEN's rules."""
