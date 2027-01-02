"""allauth's OpenAPI document, with OPEN's own headless paths (issue #223).

allauth builds its document from a fixed file and offers no hook to add a
path, so OPEN's views for ``/_allauth/openapi.json`` and ``.yaml``
(``apps/accounts/headless_views.py``) serve allauth's document with the
signup age check (ADR 0020) and password check (ADR 0039) added, and
with OPEN's account security changes (#100, ADR 0047): sessions by
opaque string ids, the app client's ``X-Device-Token`` on login and the
MFA login stage (passkey login and the passkey stage too), login's
429, the passkey stage's 401 (#466), and social login on the browser client only, with no provider token
login (#176, ADR 0151). The phone number paths, which OPEN does not
serve, are left out (#978). Passkeys (#117, ADR 0056) are named by
opaque string ids too, never a row id. This uses allauth's internal
``get_schema``: check it when upgrading allauth (a test pins the result).
"""

import copy
from typing import Any

from allauth.headless import app_settings
from allauth.headless.spec.internal.schema import get_schema
from django.urls import reverse

from apps.players.models import EARLIEST_BIRTH_YEAR

AGE_CHECK_PATH = "{client}/v1/auth/signup/age-check"
PASSWORD_CHECK_PATH = "{client}/v1/auth/signup/password-check"  # noqa: S105 - a URL path

# Back to the rest of OPEN's API from the account API reference (#578).
_LINKS_BACK = (
    "On api.openpb.org, this page's Try it out sends only GET requests, as "
    "on the OPEN API reference; run OPEN locally to try the others. OPEN's "
    "own operations, the partner contract among them, are in the "
    "[OPEN API reference](https://api.openpb.org/api/v1/docs). Partners start "
    "at the [partner docs](https://partner.openpb.org/)."
)

_DESCRIPTION = """\
Checks only a birth year and month, with the signup age screen's rules,
before the app asks for any other personal detail (a name or a location).
It reads no email address.

13 or older gets a success answer and the session keeps nothing: the
signup request still sends and checks the age itself. Under 13 gets the
same fixed refusal as signup (`signup_refused`), and the session is
flagged, so this check and every later signup in it get that refusal,
whatever age they send. Every refusal also ends a provider signup that
waits for its details, so `auth/provider/signup` then answers 409 on the
browser client. A missing or malformed value gets a field error.

The check counts against signup's rate limit.
"""

_REFUSAL_EXAMPLE = {
    "status": 400,
    "errors": [
        {
            "message": "We can't create an account with these details.",
            "code": "signup_refused",
        }
    ],
}


_PASSWORD_DESCRIPTION = """\
Checks only a password, with signup's password rules, before the app asks
for the age or any other detail. The email address is optional and is used
only to check that the password is not too similar to it: it is never
validated or looked up, so the answer is the same whether or not an
account has it.

A password that passes gets a success answer. One that fails gets a 400
with one error per failed rule, each with `param` `password` and Django's
message and code (`password_too_short`, `password_too_common`,
`password_entirely_numeric`, `password_too_similar`,
`password_breached` for a password found in a data breach, and
`password_invalid_characters` for one that is not UTF-8 text), the same errors
signup gives for that password and address. A missing, empty, or
non-string password gets a field error on `password`.

No email is sent, and a password that passes or fails writes nothing to
the session. A session whose signup was refused gets signup's fixed
refusal (`signup_refused`), which also ends a provider signup that waits
for its details. The check counts against signup's rate limit.
"""  # noqa: S105 - API document text

_PASSWORD_ERRORS_EXAMPLE = {
    "status": 400,
    "errors": [
        {
            "message": "This password is too common.",
            "code": "password_too_common",
            "param": "password",
        },
        {
            "message": "This password is entirely numeric.",
            "code": "password_entirely_numeric",
            "param": "password",
        },
    ],
}


def _common_responses(bad_request: dict[str, Any]) -> dict[str, Any]:
    """The checks' responses: 200, the given 400, allauth's 403 and 409,
    and the rate limit's 429."""
    return {
        "200": {"$ref": "#/components/responses/StatusOK"},
        "400": bad_request,
        "403": {
            "description": "Forbidden, when signup is closed.",
            "content": {
                "application/json": {
                    "schema": {"$ref": "#/components/schemas/ForbiddenResponse"}
                }
            },
        },
        "409": {
            "description": "Conflict, when the session is signed in.",
            "content": {
                "application/json": {
                    "schema": {"$ref": "#/components/schemas/ConflictResponse"}
                }
            },
        },
        "429": {"$ref": "#/components/responses/TooManyRequests"},
    }


def _password_check_operation(pinned: bool) -> dict[str, Any]:
    operation: dict[str, Any] = {
        "tags": ["Authentication: Account"],
        "summary": "Check the signup password",
        "description": _PASSWORD_DESCRIPTION,
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "properties": {
                            "email": {
                                "type": "string",
                                "description": (
                                    "Optional. Used only for the similarity "
                                    "rule, never validated or looked up."
                                ),
                            },
                            "password": {"type": "string"},
                        },
                        "required": ["password"],
                    }
                }
            },
        },
        "responses": _common_responses(
            {
                "description": (
                    "One error per failed password rule, a missing or "
                    "malformed password (a field error), or the fixed "
                    "refusal for a session whose signup was refused."
                ),
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/ErrorResponse"},
                        "examples": {
                            "password_rules": {"value": _PASSWORD_ERRORS_EXAMPLE},
                            "signup_refused": {"value": _REFUSAL_EXAMPLE},
                        },
                    }
                },
            }
        ),
    }
    if not pinned:
        operation["parameters"] = [{"$ref": "#/components/parameters/Client"}]
    return operation


def _age_check_operation(pinned: bool) -> dict[str, Any]:
    operation: dict[str, Any] = {
        "tags": ["Authentication: Account"],
        "summary": "Check the signup age",
        "description": _DESCRIPTION,
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "properties": {
                            "birth_year": {
                                "type": "integer",
                                "minimum": EARLIEST_BIRTH_YEAR,
                            },
                            "birth_month": {
                                "type": "integer",
                                "minimum": 1,
                                "maximum": 12,
                            },
                        },
                        "required": ["birth_year", "birth_month"],
                    }
                }
            },
        },
        "responses": _common_responses(
            {
                "description": (
                    "A missing or malformed value (a field error), or the "
                    "fixed refusal for an age under 13 or a flagged session."
                ),
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/ErrorResponse"},
                        "examples": {"signup_refused": {"value": _REFUSAL_EXAMPLE}},
                    }
                },
            }
        ),
    }
    if not pinned:
        operation["parameters"] = [{"$ref": "#/components/parameters/Client"}]
    return operation


_DEVICE_TOKEN = "X-Device-Token"  # noqa: S105 - a header name
_DEVICE_TOKEN_DESCRIPTION = """\
App client only. The device token the last completed login on this
install returned, if any. Send it on every request of a login (this one
and the MFA step), so a sign-in from a known install sends no new
sign-in email. The browser client uses a cookie instead.
"""  # noqa: S105 - API document text
_DEVICE_TOKEN_RETURNED = """\
App client only, on a completed login: the device token to keep and send
with the next login. It replaces any earlier one.
"""  # noqa: S105 - API document text
_SESSION_ID = {
    "type": "string",
    "description": (
        "An opaque id for the session, from the session list. Never a row id."
    ),
    "example": "3f9a1c0e8b7d4a2f9c6e5d4b3a291807",
}


_PASSKEY_ID = {
    "type": "string",
    "description": (
        "An opaque id for the passkey, from the authenticator list. Never a row id."
    ),
    "example": "9b2e7d4c1a0f8e3b6d5c4a2918f7e6d5",
}


_ADD_EMAIL_401 = (
    "Authentication or reauthentication is required. Adding an address "
    "needs a reauthentication within the reauthentication timeout. For an "
    "Account with two-factor on (TOTP or a passkey), the latest "
    "reauthentication must be a two-factor one: `auth/2fa/reauthenticate` "
    "with a TOTP code or a recovery code, or `auth/webauthn/reauthenticate` "
    "with a passkey (the `mfa_reauthenticate` flow). A password "
    "reauthentication (`reauthenticate`) is not enough there, so this 401 "
    "comes back until the two-factor step is done; then send the request "
    "again. Nothing is added or mailed before that.\n"
)


_MFA_CHANGE_401 = (
    "Reauthentication is required. For an Account with two-factor on (TOTP "
    "or a passkey), adding or removing TOTP or a passkey (the passkey "
    "creation options included) and making new recovery codes need the "
    "latest reauthentication, within the reauthentication timeout, to be a "
    "two-factor one: `auth/2fa/reauthenticate` with a TOTP code or a "
    "recovery code, or `auth/webauthn/reauthenticate` with a passkey (the "
    "`mfa_reauthenticate` flow, the only flow this 401 lists). A password "
    "reauthentication is not enough. An Account setting up its first "
    "method needs a recent reauthentication of any kind. A staff Account that "
    "has a passkey may need the passkey itself to add or remove one: the "
    "flow's `types` is then `webauthn` alone, and a code is not enough.\n"
)


_UNSEEN_CODES_401 = (
    "Reauthentication is required. Recovery codes that have not been viewed "
    "yet are shown after a reauthentication of any kind only within the "
    "reauthentication timeout of when they were made (an enrollment or new "
    "codes). After that, the latest reauthentication must be a TOTP or "
    "passkey one (`auth/2fa/reauthenticate` with a TOTP code, or "
    "`auth/webauthn/reauthenticate`; the `mfa_reauthenticate` flow, the only "
    "flow this 401 lists). A recovery code does not reveal recovery codes.\n"
)


def _add_account_security(spec: dict[str, Any], root: str, pinned: bool) -> None:
    """Sessions by string ids, the device token, and login's 429 (#100)."""
    schemas = spec["components"]["schemas"]
    schemas["Session"]["properties"]["id"] = dict(_SESSION_ID)
    schemas["EndSessions"]["properties"]["sessions"]["items"] = dict(_SESSION_ID)
    # allauth's passkey ids (list, add, rename, remove) are its row ids.
    schemas["AuthenticatorID"] = dict(_PASSKEY_ID)
    client = "{client}" if not pinned else next(iter(app_settings.CLIENTS))
    # Every completed login reads and writes it (apps/accounts/devices.py),
    # passkey login and the passkey MFA stage included (#117).
    for endpoint in (
        "auth/login",
        "auth/2fa/authenticate",
        "auth/webauthn/login",
        "auth/webauthn/authenticate",
    ):
        operation = spec["paths"][f"{root}/{client}/v1/{endpoint}"]["post"]
        operation.setdefault("parameters", []).append(
            {
                "name": _DEVICE_TOKEN,
                "in": "header",
                "required": False,
                "description": _DEVICE_TOKEN_DESCRIPTION,
                "schema": {"type": "string"},
            }
        )
        ok = operation["responses"]["200"]
        if "$ref" in ok:
            # A $ref takes no sibling keys: copy the response it names.
            name = ok["$ref"].rpartition("/")[2]
            ok = copy.deepcopy(spec["components"]["responses"][name])
        ok["headers"] = {
            _DEVICE_TOKEN: {
                "description": _DEVICE_TOKEN_RETURNED,
                "schema": {"type": "string"},
            }
        }
        operation["responses"]["200"] = ok
    # The failed login lockout answers 429 on each (apps/accounts/lockout.py).
    for endpoint in (
        "auth/login",
        "auth/2fa/authenticate",
        "auth/reauthenticate",
        "auth/2fa/reauthenticate",
        "auth/webauthn/authenticate",
        "auth/webauthn/reauthenticate",
    ):
        operation = spec["paths"][f"{root}/{client}/v1/{endpoint}"]["post"]
        operation["responses"]["429"] = {
            "$ref": "#/components/responses/TooManyRequests"
        }
    # No login waits, or the password changed since it began (#801). allauth
    # documents it on the code step only.
    passkey_step = spec["paths"][f"{root}/{client}/v1/auth/webauthn/authenticate"]
    for method in ("get", "post"):
        passkey_step[method]["responses"]["401"] = {
            "$ref": "#/components/responses/Authentication"
        }
    # Each needs a recent reauthentication (ACCOUNT_REAUTHENTICATION_REQUIRED,
    # #427): allauth documents the answer on adding an address only.
    for endpoint, method in (
        ("account/email", "patch"),
        ("account/email", "delete"),
        ("account/password/change", "post"),
    ):
        operation = spec["paths"][f"{root}/{client}/v1/{endpoint}"][method]
        operation["responses"]["401"] = {
            "$ref": "#/components/responses/AuthenticationOrReauthentication"
        }
    # Adding an address to an Account with two-factor on needs a two-factor
    # reauthentication, not the password (#464, ADR 0105): the same 401,
    # described for that case.
    add_email = spec["paths"][f"{root}/{client}/v1/account/email"]["post"]
    unauthorized = copy.deepcopy(
        spec["components"]["responses"]["AuthenticationOrReauthentication"]
    )
    unauthorized["description"] = _ADD_EMAIL_401
    add_email["responses"]["401"] = unauthorized
    # Changing the methods of an Account with two-factor on needs a two-factor
    # reauthentication too (#464, ADR 0105).
    for endpoint, method in (
        ("account/authenticators/totp", "post"),
        ("account/authenticators/totp", "delete"),
        ("account/authenticators/recovery-codes", "post"),
        ("account/authenticators/webauthn", "get"),
        ("account/authenticators/webauthn", "post"),
        ("account/authenticators/webauthn", "delete"),
    ):
        operation = spec["paths"][f"{root}/{client}/v1/{endpoint}"][method]
        unauthorized = copy.deepcopy(
            spec["components"]["responses"]["ReauthenticationRequired"]
        )
        unauthorized["description"] = _MFA_CHANGE_401
        operation["responses"]["401"] = unauthorized
    # The hourly limit on changes to sign-in methods (#976).
    for endpoint, method in (
        ("account/authenticators/totp", "post"),
        ("account/authenticators/totp", "delete"),
        ("account/authenticators/recovery-codes", "post"),
        ("account/authenticators/webauthn", "post"),
        ("account/authenticators/webauthn", "delete"),
        ("account/providers", "delete"),
    ):
        operation = spec["paths"][f"{root}/{client}/v1/{endpoint}"][method]
        operation["responses"]["429"] = {
            "$ref": "#/components/responses/TooManyRequests"
        }
    codes = spec["paths"][f"{root}/{client}/v1/account/authenticators/recovery-codes"]
    unauthorized = copy.deepcopy(
        spec["components"]["responses"]["ReauthenticationRequired"]
    )
    unauthorized["description"] = _UNSEEN_CODES_401
    codes["get"]["responses"]["401"] = unauthorized


_BROWSER_ONLY = (
    "Social login is served on the browser client only (#176, ADR 0151): "
    "on the app client this path answers 404."
)


def _browser_only_social_login(
    spec: dict[str, Any], root: str, pinned: bool, clients: list[str]
) -> None:
    """Social login as OPEN serves it: no provider token login on either
    client, and the other provider paths on the browser client only."""
    for path in [p for p in spec["paths"] if p.endswith("/auth/provider/token")]:
        del spec["paths"][path]
    client = clients[0] if pinned else "{client}"
    for endpoint in ("auth/provider/signup", "account/providers"):
        for operation in (
            spec["paths"].get(f"{root}/{client}/v1/{endpoint}", {}).values()
        ):
            text = operation.get("description", "").rstrip()
            operation["description"] = f"{text}\n\n{_BROWSER_ONLY}".lstrip()


def _no_phone_numbers(spec: dict[str, Any], root: str, client: str) -> None:
    """Leave out allauth's phone paths, a 404 on both clients (#978)."""
    for endpoint in ("account/phone", "auth/phone/verify", "auth/phone/verify/resend"):
        spec["paths"].pop(f"{root}/{client}/v1/{endpoint}", None)


def open_schema() -> dict[str, Any]:
    """allauth's document, with the signup age and password checks for
    each client and OPEN's account security changes."""
    spec: dict[str, Any] = get_schema()
    clients = list(app_settings.CLIENTS)
    # The headless root, as allauth's own paths use it.
    root = reverse("headless:openapi_yaml").rpartition("/")[0]
    # allauth names the client in the path, or pins it when only one is on.
    pinned = len(clients) == 1
    for template, operation in (
        (AGE_CHECK_PATH, _age_check_operation(pinned)),
        (PASSWORD_CHECK_PATH, _password_check_operation(pinned)),
    ):
        path = template.replace("{client}", clients[0]) if pinned else template
        spec["paths"][f"{root}/{path}"] = {"post": operation}
    _add_account_security(spec, root, pinned)
    _browser_only_social_login(spec, root, pinned, clients)
    _no_phone_numbers(spec, root, clients[0] if pinned else "{client}")
    info = spec.setdefault("info", {})
    info["description"] = (
        f"{info.get('description', '').rstrip()}\n\n{_LINKS_BACK}"
    ).lstrip()
    return spec
