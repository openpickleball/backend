# 0129. The API reference page at /api/v1/docs

- Status: Proposed
- Date: 2026-12-11
- Amends: [ADR 0005](0005-api-versioning-and-error-format.md) (the docs page and the document it reads), [ADR 0040](0040-security-headers-and-cookies.md) (both reference pages take their Swagger UI settings from one function)

This answers issue #578. It records the decisions the issue asked for; the owner runs the backlog autonomously, so the issue's recommendations and the cautious answers are taken.

## Context

Partners land on `https://api.openpb.org/api/v1/docs` from the partner docs site, the README, and search. It was django-ninja's stock Swagger UI: one paragraph of description with no links, 16 tags in router mount order with no descriptions, no `contact`, `license`, or `servers`, Try it out able to run every write against production with any pasted credentials, every tag expanded, and a 549 KB document served `Cache-Control: private` with no `ETag`, rebuilt on every load. The page must keep running under the Content Security Policy (ADR 0040): no CDN and no inline script.

## Decision

- **The document leads with the partner contract.** `info.description` (`config/api_docs.py`, `API_DESCRIPTION`) is short Markdown that links the partner docs, the integration steps (the quick start, #97, does not exist yet), the error code reference, ADR 0121, the sandbox guide, the status page, the account API reference, and the organization security policy. It keeps the demonstration rating and reliability text and the six-month promise. `info.contact` is OPEN with the organization's `SUPPORT.md`, never a personal email, and `info.license` is Apache-2.0, the specification's license.
- **Tags in a fixed order.** `API_TAGS` declares every tag the document uses, in this order: `partner`, `log in with open`, `status`, `health`, then `ratings` and `rankings`, then the OPEN app's other tags. Each has a one-line description. Every tag whose operations only serve the OPEN app ends with the same sentence (`APP_ONLY`): "Used by the OPEN app. Not part of the partner contract; may change without notice." A test keeps the declared tags equal to the tags in use.
- **Servers follow `BACKEND_URL`.** The served document's `servers` is `BACKEND_URL`, or none when it is empty, so a local or sandbox page points at itself. The committed `openapi/openapi.json` always names `https://api.openpb.org` (`PUBLISHED_API_ORIGIN`), whatever the export ran with.
- **PartnerAuth stays an `http` bearer scheme.** Describing it as `oauth2` with `clientCredentials` and `authorizationCode` flows would let Authorize fetch a token, but oasdiff 1.42.0 reports the change as `api-security-component-type-changed`, an error, so the partner contract check would fail without the `breaking-change-approved` label. The contract is more valuable than the button. The scheme's description says how to get a token (POST `/oauth/token/`, `client_credentials` with the `scope`, or the authorization code grant with PKCE for Log in with OPEN), to paste only the token under Authorize, and links the integration guide. `SessionAuth` and `SessionTokenAuth` stay, and their descriptions start "OPEN app only."
- **Try it out is GET only on production.** Swagger UI's settings come only from `swagger_settings()`: collapsed (`docExpansion: "none"`), a filter box, request duration shown, no Schemas section, Try it out off until chosen, and `supportedSubmitMethods: ["get"]` unless DEBUG or `OPEN_SANDBOX` is on, where every method works. This also hides the read-only POST rating lookup on production; the description points to the sandbox. `persistAuthorization` is never set, so a pasted token stays in memory, never in localStorage.
- **Both pages share it.** `/api/v1/docs` renders `apps/openapi/templates/openapi/swagger.html` (`OpenSwagger`), titled "OPEN API reference", and allauth's `/_allauth/openapi.html` is titled "OPEN account API reference". Both load django-ninja's bundled assets from the static files and render the settings with the `swagger_settings` template tag as one `application/json` block. The CSP does not change. allauth's document links back to the API reference and the partner docs.
- **The document is cached.** `config.api_docs.openapi_json` replaces django-ninja's document view (through `OpenNinjaAPI._get_urls`, a private hook in django-ninja 1.8 that a test pins). It builds the document once per process (cleared when a setting changes, for tests) and serves it with a strong `ETag` (the body's SHA-256), `Cache-Control: public, max-age=300`, and 304 on a matching `If-None-Match` (exact, weak, in a list, or `*`). It answers GET and HEAD only. It reads nothing from the request but the path, so every caller gets the same bytes and no cookie is set.

## Consequences

- Partners see their operations first, with a way to get a token and links to everything else. The page cannot change production records.
- The edge may still rewrite `Cache-Control` (production showed `private` and `cf-cache-status: BYPASS` before this change); check after deploy. `Vary: Cookie` from the session middleware stays, but the content never differs by cookie.
- With `BACKEND_URL` set to another origin than the page's, `connect-src 'self'` blocks Try it out. Leave it empty locally, or set it to the page's own origin.
- When the quick start page (#97) exists, the description's integration link moves to it.
- A django-ninja upgrade must keep `_get_urls` and the `openapi-json` URL name, or the resolve test fails.

## Alternatives considered

- **An `oauth2` PartnerAuth.** Rejected above: a breaking change to the partner contract for a convenience on one page.
- **Keep Try it out on everywhere with a warning.** A warning does not stop a mistaken write against real records during the pilot (#68).
- **A custom script for the page.** Not needed: django-ninja's init script reads every setting from the JSON block, so the CSP stays as it is.
