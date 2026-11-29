"""The OAuth scopes a partner operation can require (issue #27).

``PartnerAuth`` (``apps.partners.auth``) accepts only these names, so an
operation cannot declare a scope that does not exist. The names are the
ones issue #28 lists. #28 also makes the token endpoint issue them
(``OAUTH2_PROVIDER["SCOPES"]``) and limits each application to the scopes
it was approved for. Until then the token endpoint issues none of them,
so no token passes a ``PartnerAuth`` check.
"""

from enum import StrEnum


class Scope(StrEnum):
    """An OAuth scope, by its name on the wire."""

    MATCHES_READ = "matches:read"
    MATCHES_WRITE = "matches:write"
    RATINGS_READ = "ratings:read"
    PROFILE_READ = "profile:read"
    WEBHOOKS_MANAGE = "webhooks:manage"
