"""Errors that the admin site (``config/admin.py``) tells apart. Here, so an
app's admin module can raise them without importing the site."""

from django.core.exceptions import PermissionDenied


class AdminSessionEnded(PermissionDenied):
    """The staff member's session ended while the request waited for a lock
    (#859). The answer is the usual 403. It refuses nobody a permission, so it
    is not counted as one (#816)."""
