# 0067. Bearer token authentication for partner operations

- Status: Proposed
- Date: 2026-11-28
- Amended by: [ADR 0068](0068-client-credentials-scopes-and-token-lifetime.md) (the token endpoint issues the `Scope` names, within each application's Scope Set, and `PartnerAuth` also checks the Scope Set)
- Amended by: [ADR 0114](0114-where-the-partner-sandbox-runs.md) (#74: no production application gets a sandbox token; sandbox credentials come only from a sandbox deployment)
- Amended by: [ADR 0115](0115-log-in-with-open.md) (#75: a token with an Account is capped by the linking scopes, not the Scope Set, and needs a confidential application)
- Amended by: [ADR 0118](0118-organizer-application-grants-self-service.md) (#231: `PartnerAuth(any_of=...)` accepts a token that holds every scope of at least one alternative; its 403 names every scope of every alternative, and the OpenAPI document lists one security requirement per alternative)
- Amended by: [ADR 0180](0180-ai-assistants-are-their-own-kind-of-application.md) (#942: `PartnerAuth` refuses every token of an AI assistant)
- Amended by: [ADR 0192](0192-reads-of-an-ai-assistant.md) (#946: a second kind of bearer token, an AI assistant's API token, works on seven of the app's own reads. `PartnerAuth` never takes it)

## Context

Partner operations (#31, #32, #72, #83) take an OAuth 2.0 access token from django-oauth-toolkit, not an Account's session. django-oauth-toolkit ships a ninja auth class, `HttpOAuth2`, that checks a token and its scopes (decision Q2 in #1). It does not know whether a Partner Application is approved, it lets any valid token in when an operation lists no scopes, and it answers every refusal the same way, so a token without a scope cannot be told from an invalid one.

The token endpoint is #28's work and the approval service is #29's. The auth class must not depend on how tokens are issued, so #28, #75 (authorization code tokens), #83, and the MCP server (#251) can all use it.

## Decision

- `apps.partners.auth.PartnerAuth(scopes=[...])` subclasses `HttpOAuth2`. django-oauth-toolkit still checks the token (it exists, it has not expired, it matches the resource it was issued for, and `is_usable()`, which `PartnerApplication` does not override yet). OPEN then checks that the token has a Partner Application, that the application is approved, that the token's Account, if it has one, is active, and that the token holds every scope the operation declares.
- Scopes are the names in `apps.partners.scopes.Scope`. An operation must declare at least one, and an unknown name stops the operation from being defined. No operation can be reached with a token for want of a scope, and a scope on a token that no operation declares grants nothing.
- The token is read only from the `Authorization: Bearer` header. A token in the query string is refused, even next to a header, and a token in a form body is ignored.
- Refusals follow RFC 6750, with OPEN's `ErrorResponse` body and fixed text:
  - no bearer token: 401 `unauthorized`, `WWW-Authenticate: Bearer realm="OPEN"`;
  - any token that fails a check other than the scope check: the same 401 with `error="invalid_token"`, whatever the reason, so the answer never says whether a token exists, expired, or belongs to an unapproved application;
  - a valid token without a declared scope: 403 `insufficient_scope`, with `error="insufficient_scope"` and the operation's scopes in the header.
  No response repeats the token.
- `request.auth` is the access token, with its application loaded, and `request.user` is the token's Account or `AnonymousUser`.
- A request with no bearer token, or an invalid one, passes to the next method in the operation's auth list, so an operation can accept a player's token and `account_auth` together (#250). The challenge is added only to the 401 that follows when every method refused. A missing scope ends the list with its 403, so `PartnerAuth` goes last, and the declared scopes are always all required.
- A query string that oauthlib cannot parse gets a 400 `bad_request`, as django-oauth-toolkit's own class answers.
- The OpenAPI document names the scheme `PartnerAuth` (HTTP bearer), lists each operation's scopes in its security requirement, and documents the challenge header on its 401 and 403.

## Consequences

- Issue #27 asked for a 401 on every refusal. A missing scope gets a 403 instead, as RFC 6750 says, so a partner can tell a token to renew from a scope to request. #83's criteria already allow either.
- Until #28 defines the scopes, the token endpoint issues none of them, so no issued token reaches a partner operation.
- Revoking a token deletes it, so it is refused at once. Revoking an application (#29) must delete its tokens or clear its approval; either one refuses its tokens on the next request.
- `config.throttling.account_throttle` keys on `request.auth.pk`, which is the token's here, so partner operations take `config.throttling.partner_throttle` instead, keyed by the token's application (#119, ADR 0030).
- No partner operation was in the public document when this was decided. The tests mount placeholder operations, one per scope, on a test-only API. The partner match operations (#32, ADR 0085) are the first in it.

## Alternatives considered

- **`HttpOAuth2` as it is.** It does not check approval, it accepts an empty scope list, and it cannot answer a missing scope with 403.
- **A bearer class written from scratch.** It would repeat django-oauth-toolkit's token checks (hashed lookup, expiry, resource indicators), which are maintained upstream.
- **Approval in `PartnerApplication.is_usable()`.** django-oauth-toolkit checks it on every token and at the token endpoint. The token endpoint's rules for sandbox and unapproved applications are #29's and #74's to decide, so approval stays in the auth class for now.
- **A 401 for a missing scope, as the issue first said.** It hides which problem the partner must fix and departs from RFC 6750.
