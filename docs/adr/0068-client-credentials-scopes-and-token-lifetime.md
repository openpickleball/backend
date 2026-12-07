# 0068. Client credentials tokens: scopes, Scope Sets, and lifetimes

- Status: Proposed
- Amended by: [ADR 0115](0115-log-in-with-open.md) (#75: the authorization code and refresh token grants, for applications with the Log in with OPEN approval)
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
- **Enforcement** goes through django-oauth-toolkit's extension points: `SCOPES_BACKEND_CLASS` is `apps.partners.oauth.PartnerScopes`, and `OAUTH2_VALIDATOR_CLASS` is `apps.partners.oauth.PartnerOAuth2Validator`. The token view (`apps.partners.views.TokenView`) adds the throttle and one device code reroute (below).
  - **Grant types.** Only the grants in `apps.partners.oauth.ISSUED_GRANT_TYPES` are issued, today only `client_credentials`, checked before django-oauth-toolkit's own grant check, whatever grant type the application is registered for. Every other grant (`password`, `authorization_code`, `refresh_token`, device code, an unknown one) is refused with no token. #75 adds `authorization_code` and `refresh_token`.
  - **Password grant.** `PartnerOAuth2Validator.validate_user` always returns False. oauthlib checks an Account's username and password before it checks the grant type, so without this a client with valid credentials could test Account passwords at the token endpoint even though no token is issued.
  - **Device code grant.** django-oauth-toolkit's `TokenView.post` looks a device code up before any client authentication (a 404, or a 500 when the code is missing), and its default `OAUTH_PRE_TOKEN_VALIDATION` hook does the same inside oauthlib. Settings set `OAUTH_PRE_TOKEN_VALIDATION` to `[]`, and `TokenView.post` sends a device code request through the normal oauthlib flow while the grant is not issued, so the client authenticates first (401 on bad credentials) and the grant is then refused (400 `unauthorized_client`). Both must be revisited if a device grant is ever issued.
  - **Approval.** Only an approved application gets a token. An unapproved one gets 400 `unauthorized_client`.
  - **Scopes at issuance.** Every requested scope must be a `Scope` in the application's Scope Set, and none may be named twice, or the request gets 400 `invalid_scope`. A read-only application cannot get `matches:write`.
  - **Refresh.** A refreshed token (#75) keeps only its original scopes that the application still holds. When it holds none of them, the refresh gets 400 `invalid_scope` and nothing is issued or rotated: oauthlib's refresh grant never calls `validate_scopes`, so `get_original_scopes` refuses it. A refresh that names a scope twice also gets 400 `invalid_scope`, refused in `get_original_scopes`, since oauthlib's refresh grant compares the requested scopes only against the original ones.
- **Scopes at request time.** `PartnerAuth` checks an operation's scopes against both the token's scopes and the application's current Scope Set, so a token issued before the set narrowed reaches nothing the application lost (403 `insufficient_scope`). It stays grant-agnostic.
- **Lifetimes.** An access token lives `OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS` (default 3600, 60 to 3600). A refresh token lives `OAUTH_REFRESH_TOKEN_EXPIRE_DAYS` (default 30, 1 to 36500) after its access token expires: django-oauth-toolkit refuses it after that, and `cleartokens` removes it. `ROTATE_REFRESH_TOKEN` and `REFRESH_TOKEN_REUSE_PROTECTION` are on: reusing a rotated refresh token revokes the tokens issued from it.
- **Grace period.** `REFRESH_TOKEN_GRACE_PERIOD_SECONDS` is fixed at 0 in settings, never read from the environment: django-oauth-toolkit's system check `oauth2_provider.E001` refuses any grace period with hashed token storage.
- **Secrets at rest.** Client secrets stay hashed and are shown once (ADR 0010). Access and refresh tokens are stored hashed: the row's `token` is empty and `token_checksum` is the SHA-256 of the raw token, which appears only in the token response. No response or log line repeats a client secret or token, and Sentry receives neither. oauthlib logs each token response, raw tokens included, at DEBUG, so settings pin the `oauthlib` logger at INFO (`LOGGING`): a DEBUG root logger or Sentry logs can never emit a raw token.
- **Throttle.** `/oauth/token/` and `/oauth/revoke_token/` share one budget per client IP (`config.throttling.client_ip_bucket`, so the `CLIENT_IP_HEADER` rules of ADR 0030 apply), with a minute and a day window: `OAUTH_TOKEN_THROTTLE_PER_MINUTE` (default 30) and `OAUTH_TOKEN_THROTTLE_PER_DAY` (default 1000), each 1 to 1000000, read on each request. The throttle counts in the view's `dispatch`, before the body is read or the client checked, so a refused token request counts too. Windows are checked in order (ADR 0030): a request the minute window refuses is not counted in the day window. The body limit's 413 (ADR 0040) comes earlier, in middleware, and is not counted. Past a limit the answer is 429 with the `ErrorResponse` body (`throttled`, fixed text, no items, as the body limit's 413 there), `Retry-After` in whole seconds, and `Cache-Control: no-store`.

## Consequences

- No issued token reaches an operation outside its application's Scope Set, at issuance or later.
- #29's approval service writes `approved_at`, `approved_by`, and `scope_set` together. Clearing approval must clear the Scope Set too, or the database refuses the write.
- The throttle trusts `CLIENT_IP_HEADER`, as ADR 0030's throttles do. A request with no valid value falls into one fallback bucket, shared by every such request, so one unauthenticated client can use up the minute and day budget for every partner in it (a day-long `Retry-After` once the day limit is hit). Whether App Platform replaces a client-sent `do-connecting-ip` header is unverified (#61): if it passes one through, a client can both escape the limit and use up another IP's bucket. The #61 check must pass before any partner relies on these endpoints.
- Applications approved before this change have an empty Scope Set after migration `0005` and get no token until a Scope Set is written. Only #29's approval service, or an `update_fields` write from a shell, can write one.
- The defaults (a 30-day refresh lifetime, 30 requests a minute and 1000 a day per IP) are choices a maintainer may change through the environment.
- A new scope or Scope Set (#250's read scope, #75's linking) is one entry in `apps/partners/scopes.py`.

## Alternatives considered

- **Custom token view logic.** django-oauth-toolkit's scopes backend and validator are its supported extension points, so the scope, approval, and grant rules live there. The view adds only the throttle and the device code reroute, which django-oauth-toolkit's view handles before the validator runs.
