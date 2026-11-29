# 0068. Client credentials tokens: scopes, Scope Sets, and lifetimes

- Status: Proposed
- Date: 2026-11-28

## Context

Before #28, the token endpoint (`/oauth/token/`) issued a token to any Partner Application with valid credentials, approved or not, with django-oauth-toolkit's default `read write` scopes and a ten-hour lifetime. Refresh tokens never expired, so `cleartokens` could not remove them. The endpoint had no request limit. `PartnerAuth` (ADR 0067) checks scopes, but no issued token held an OPEN scope.

Partners use the client credentials grant. #75 adds authorization code tokens and refresh tokens, #83 and the MCP server (#251) use the same tokens, and #29 adds the approval service.

## Decision

- **Scopes.** `apps.partners.scopes.Scope` is the one list of scope names. Each has a plain-language description (`SCOPE_DESCRIPTIONS`), and `OAUTH2_PROVIDER["SCOPES"]` is built from it. `DEFAULT_SCOPES` is empty: a token request must name its scopes, and a request with no scope (missing or blank) gets 400 `invalid_scope`.
- **Scope Sets.** An approved application holds the scopes of one named Scope Set, kept in one mapping (`SCOPE_SETS`), so a later set is one entry:
  - `read_only`: `ratings:read`, `webhooks:manage`;
  - `submitter`: all five scopes.
- **Storage.** `PartnerApplication.scope_set` is one `CharField` with `ScopeSet` choices (`""`, `read_only`, `submitter`), `editable=False`, and one of the approval fields (`APPROVAL_FIELDS`): written only through `update_fields`, never by a full `save()`, and refused on a new application. Check constraints keep it to a known value and empty while the application is unapproved. An application holds exactly its Scope Set's scopes while approved, and none otherwise (`scopes_for`). No production code writes it until #29's approval service; in tests, `approve(application, scope_set=ScopeSet.SUBMITTER)` does.
- **Enforcement** goes through django-oauth-toolkit's extension points, with no token view logic beyond the throttle: `SCOPES_BACKEND_CLASS` is `apps.partners.oauth.PartnerScopes`, and `OAUTH2_VALIDATOR_CLASS` is `apps.partners.oauth.PartnerOAuth2Validator`.
  - **Grant types.** Only the grants in `apps.partners.oauth.ISSUED_GRANT_TYPES` are issued, today only `client_credentials`, checked before django-oauth-toolkit's own grant check, whatever grant type the application is registered for. Every other grant (`password`, `authorization_code`, `refresh_token`, device code, an unknown one) is refused with no token. The password grant never checks an Account's password, and a device code request authenticates the client before anything else. #75 adds `authorization_code` and `refresh_token`.
  - **Approval.** Only an approved application gets a token. An unapproved one gets 400 `unauthorized_client`.
  - **Scopes at issuance.** Every requested scope must be a `Scope` in the application's Scope Set, or the request gets 400 `invalid_scope`. A read-only application cannot get `matches:write`.
  - **Refresh.** A refreshed token (#75) keeps only its original scopes that the application still holds.
- **Scopes at request time.** `PartnerAuth` checks an operation's scopes against both the token's scopes and the application's current Scope Set, so a token issued before the set narrowed reaches nothing the application lost (403 `insufficient_scope`). It stays grant-agnostic.
- **Lifetimes.** An access token lives `OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS` (default 3600, 60 to 3600). A refresh token lives `OAUTH_REFRESH_TOKEN_EXPIRE_DAYS` (default 30, 1 to 36500), so `cleartokens` removes it. `ROTATE_REFRESH_TOKEN` and `REFRESH_TOKEN_REUSE_PROTECTION` are on: reusing a rotated refresh token revokes the tokens issued from it.
- **Grace period.** `REFRESH_TOKEN_GRACE_PERIOD_SECONDS` is fixed at 0 in settings, never read from the environment: django-oauth-toolkit's system check `oauth2_provider.E001` refuses any grace period with hashed token storage.
- **Secrets at rest.** Client secrets stay hashed and are shown once (ADR 0010). Access and refresh tokens are stored hashed: the row's `token` is empty and `token_checksum` is the SHA-256 of the raw token, which appears only in the token response. No response or log line repeats a client secret or token, and Sentry receives neither.
- **Throttle.** `/oauth/token/` and `/oauth/revoke_token/` share one budget per client IP (`config.throttling.client_ip_bucket`, so the `CLIENT_IP_HEADER` rules of ADR 0030 apply), with a minute and a day window: `OAUTH_TOKEN_THROTTLE_PER_MINUTE` (default 30) and `OAUTH_TOKEN_THROTTLE_PER_DAY` (default 1000), each 1 to 1000000, read on each request. Every request counts, before the body is read. Past a limit the answer is 429 with the `ErrorResponse` body (`throttled`, fixed text, no items, as the body limit's 413 there), `Retry-After` in whole seconds, and `Cache-Control: no-store`.

## Consequences

- No issued token reaches an operation outside its application's Scope Set, at issuance or later.
- #29's approval service writes `approved_at`, `approved_by`, and `scope_set` together. Clearing approval must clear the Scope Set too, or the database refuses the write.
- The throttle trusts `CLIENT_IP_HEADER`, as ADR 0030's throttles do: whether App Platform replaces a client-sent `do-connecting-ip` header is unverified until the deploy-time check on #61 passes. Until then a client that sets the header can spread its requests over many buckets.
- The defaults (a 30-day refresh lifetime, 30 requests a minute and 1000 a day per IP) are choices a maintainer may change through the environment.
- A new scope or Scope Set (#250's read scope, #75's linking) is one entry in `apps/partners/scopes.py`.

## Alternatives considered

- **Custom token view logic.** django-oauth-toolkit's scopes backend and validator are its supported extension points; the view only adds the throttle.
